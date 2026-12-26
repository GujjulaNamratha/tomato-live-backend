# Tomato Live — order dispatch & tracking backend

A FastAPI backend with PostgreSQL transaction-safe orders and rider capacity, Redis GEO + heartbeat location ingestion, a durable delayed job queue, JWT, SSE and grounded support. No frontend required.

## Run locally (Windows PowerShell)

Install/start Docker Desktop. Extract this project, open its directory in VS Code, and run:

```powershell
$env:JWT_SECRET = [guid]::NewGuid().ToString("N") + [guid]::NewGuid().ToString("N")
docker compose up --build -d
docker compose logs -f api
```

Press Ctrl+C to exit logs (containers continue running). Visit http://localhost:8000/docs and http://localhost:8000/health. Database schema initializes automatically. To stop: `docker compose down`. To reset all local data (destructive): `docker compose down -v`.

### Test and simulate

```powershell
docker compose exec api python -m pytest tests/test_unit.py -q
docker compose exec -e TEST_BASE_URL=http://localhost:8000 api python -m pytest tests/test_integration.py -v
docker compose exec api python -m scripts.simulator --orders 200 --riders 100 --duration 60
# Evaluation-sized traffic:
docker compose exec api python -m scripts.simulator --orders 300 --riders 100 --duration 120
```

Run integration/simulation only against a disposable deployment; these create persistent test data. Use a fresh database for independent runs. The simulator reports actual results, not prefilled benchmarks. 100 riders with capacity 2 cannot simultaneously carry 300 orders; completed deliveries free capacity.

## Deploy / submit

1. Create an **empty public GitHub repo** after the brief unlocks, named `tomato-live-backend`.
2. Open PowerShell in this project folder:
   ```powershell
   git init
   git add .
   git commit -m "Build Tomato Live dispatch backend"
   git branch -M main
   git remote add origin https://github.com/YOUR_USERNAME/tomato-live-backend.git
   git push -u origin main
   ```
   If you created the repo with a README, first run `git pull origin main --allow-unrelated-histories` and resolve conflicts or use an empty repo.
3. In Railway, create a project, add PostgreSQL and Redis services, then deploy the public repo as a service using its Dockerfile. Use private networking URLs. Configure variables:
   - `DATABASE_URL`: PostgreSQL service URL (e.g. reference `${{Postgres.DATABASE_URL}}`).
   - `REDIS_URL`: Redis service URL (e.g. `${{Redis.REDIS_URL}}`).
   - `JWT_SECRET`: random 32+ character secret, not the local default.
   - `PAYMENT_WEBHOOK_SECRET=whsec_aiopen_r2_test`
   - `ENABLE_EVAL_ACTORS=true` (only during evaluation; disable afterward).
   - `RUN_WORKER=true`, `DISPATCH_WORKERS=4`.
   - Optional: `OPENAI_API_KEY`, `OPENAI_MODEL`, `ADMIN_BOOTSTRAP_TOKEN`.
   Railway supplies PORT; the Docker command uses it. Service reference names must match your actual service names.
4. Generate a public domain for the API, open `https://YOUR-DOMAIN/health` and `/docs`, and run the simulator against that URL:
   ```powershell
   docker compose exec api python -m scripts.simulator --url https://YOUR-DOMAIN --orders 10 --riders 5 --duration 5
   ```
5. Submit public GitHub URL and deployed API URL. Public deployment and repository creation must be done in your account.

The API starts independent asyncio dispatch tasks during application lifespan (not HTTP handlers). Alternatively, set RUN_WORKER=false in the API and start a separate worker with `python -m app.dispatch` using identical DB/Redis variables. Multiple worker processes safely consume the queue.

## API walkthrough

API docs: **/docs** (OpenAPI JSON: /openapi.json).

All actor routes use `Authorization: Bearer <token>`. Ordinary registration/login at /api/auth/register and /api/auth/login. Admin bootstrap requires a private environment token and X-Admin-Token header. Public registration cannot select admin.

### Create test actors (exact evaluator hook)
POST /api/eval/actors
```json
{"riders":2,"restaurants":1,"customers":1,"near":{"lat":17.385,"lng":78.4867},"rider_capacity":2}
```
Returns riders with id/token/capacity and restaurants/customers with id/token. Riders begin with online locations; send pings every five seconds. This endpoint is gated by ENABLE_EVAL_ACTORS.

### Lifecycle

1. Customer POST /api/orders with header Idempotency-Key: unique-value.
   ```json
   {"restaurant_id":"RESTAURANT_ID","total":250,"delivery_location":{"lat":17.39,"lng":78.49}}
   ```
   Alternatively provide items with name, quantity and price. Pickup defaults to restaurant coordinates; delivery defaults to actor coordinates if omitted. Explicit pickup_location and delivery_location are supported; aliases pickup, dropoff, dropoff_location, delivery, total_amount and flat coordinate fields are also accepted.
   Response includes id, status, total, payment_status, rider_id. Same key+same normalized order returns existing order; different order with same key returns 409.
2. Signed mock payment POST /api/payments/webhook (see below).
3. Restaurant POST /api/orders/{id}/status body {"status":"ACCEPTED"}.
4. Restaurant POST same endpoint body {"status":"READY"}. This queues a durable job and immediately returns.
5. Rider POST /api/riders/{id}/location with {"lat":17.385,"lng":78.4867}.
6. Rider GET /api/riders/{id}/offers ({"offers":[{"offer_id":"...","order_id":"...","expires_at":"..."}]}).
7. Rider POST /api/riders/{id}/offers/{offerId}/accept (no body).
8. Assigned rider POST /api/orders/{id}/status with PICKED_UP, then DELIVERED.
9. Customer GET /api/orders/{id}. SSE: GET /api/orders/{id}/track with Bearer token. From PowerShell:
   ```powershell
   curl.exe -N -H "Authorization: Bearer CUSTOMER_TOKEN" http://localhost:8000/api/orders/ORDER_ID/track
   ```
   The stream sends an initial snapshot and changed status/location/ETA, heartbeat comments, and closes on terminal states. Reconnect for latest snapshot; no historical replay.
10. Customer POST /api/support/ask with {"order_id":"ORDER_ID","question":"Why is my order late?"}. Returns answer, order_status, delay_reason, eta_minutes and tools_used.

### Mock webhook signing (Python)

```python
import hashlib, hmac, json, time, uuid, httpx
order_id = "REPLACE_ORDER_ID"
raw = json.dumps({"id": str(uuid.uuid4()), "type":"payment.succeeded",
                  "data":{"order_id":order_id,"amount":250}}, separators=(",",":")).encode()
t = str(int(time.time()))
v1 = hmac.new(b"whsec_aiopen_r2_test", t.encode()+b"."+raw, hashlib.sha256).hexdigest()
print(httpx.post("http://localhost:8000/api/payments/webhook", content=raw,
                 headers={"Content-Type":"application/json","X-Signature":f"t={t},v1={v1}"}).json())
```
HMAC uses raw bytes, constant-time comparison and a five-minute timestamp window. Exact event replays acknowledge with processed=false and cannot repeat the side effect. Reused event ID with altered payload is rejected. Amount must equal total. Payment must succeed before ACCEPTED.

## Architecture and race protection

```mermaid
flowchart LR
  C[Customer / Restaurant / Rider] --> A[FastAPI JWT REST API]
  A --> P[(PostgreSQL orders + offers + delayed jobs)]
  A --> R[(Redis GEO + heartbeat)]
  P --> W[Async dispatch worker]
  R --> W
  W --> P
  P --> S[SSE tracking / support tools]
  R --> S
  S --> C
```

- **Queue:** PostgreSQL dispatch_jobs is a persistent delayed-job queue. The READY transition and enqueue commit atomically in one transaction; no dual-write gap. Worker claims jobs with FOR UPDATE SKIP LOCKED; crashes roll back work. Pending offer expiry is itself a scheduled queue job. Failed dispatch retries after two seconds.
- **Assignment invariant:** lock order first, then rider. Worker acquires nearest live candidate's rider row with SKIP LOCKED. Every offer reserves a capacity slot; accept converts reserved to active in one transaction. DB CHECK enforces active + reserved <= capacity. Partial unique indexes restrict each order to one pending and one accepted offer. Repeated accept by same rider is idempotent. Different concurrent jobs cannot bypass the locked order or rider rows.
- **30 seconds:** acceptance checks database clock after order and rider locks. A late accept returns 409 even before the expiry worker runs. Expiry releases capacity and tries next online rider, avoiding recent timeouts.
- **Locations:** Redis GEOADD indexed nearest search + heartbeat JSON TTL 60s in one atomic pipeline. No PostgreSQL write per ping. Stale GEO members are filtered with MGET. Large multi-city deployment should shard geo indexes and periodically prune stale GEO members; this MVP keeps one city index.
- **State:** PLACED -> ACCEPTED -> READY -> PICKED_UP -> DELIVERED. Customer can cancel PLACED only; restaurant/admin may cancel before pickup. Cancellation releases reservations/active capacity and flags paid order for mock refund; no real payment transfer.
- **Realtime:** SSE checks authoritative order/latest rider snapshot every second, sending only changes; works across API replicas without sticky sessions. ETA uses straight-line Haversine distance times 1.3, assumed 25 km/h and pre-pickup wait; no routing or traffic service.
- **Support:** optionally an OpenAI model makes tool-selection calls. Server executes only allowlisted tools on the authorized order. Deterministic renderer uses real status, ETA, and delay evidence so no fabricated status; fallback uses the same tools without requiring a key. Delay labels are returned for ops; 20-minute preparation and 60-minute delivery thresholds are heuristic.
- **Bonus:** Redis atomic fixed-window rate limits for order creation, location, support and auth. Rider capacity supports up to two simultaneous orders by default, but route-optimized batching and surge pricing are not implemented.
- **Security:** known webhook secret and open eval actor hook are intentionally required for grading, not production security defaults. Disable hook and rotate credentials after evaluation. Item prices are mock client-supplied or explicit totals; production requires trusted menu pricing. Admin uses private bootstrap; no admin self-registration. SSE authorization is checked on connection. Error format: {"error":{"code":"...","message":"..."}}.

## Source layout

- app/main.py — FastAPI endpoints, authorization and transactional lifecycle.
- app/schema.sql + db.py — idempotent schema setup and durable enqueue.
- app/dispatch.py — async queue worker and offer expiration.
- app/location.py — Redis GEO and ETA.
- app/security.py — JWT, password hashing, HMAC.
- app/schemas.py — typed inputs.
- app/support.py — order-data tools and model-independent factual response.
- tests/ — unit and live integration tests.
- scripts/simulator.py — concurrent order submission and moving riders.
- Dockerfile, docker-compose.yml, railway.toml — local and deployment configuration.

## Verification

Run the commands above on your deployment before submission. No benchmark is claimed until the simulator has actually run. Docker/Railway deployment requires your account and environment; validate /health and /docs before submitting.

### Initial verification in the build environment

- Python syntax compilation and OpenAPI generation succeeded.
- Four unit tests passed (signature, ETA, order validation, route contract).
- Live PostgreSQL/Redis integration tests and simulator could not be executed here because local server sockets are prohibited by the execution environment. They must be run after starting Docker or against your deployed API.
- Docker image build and public hosting were not verified here. No deployment URL or public repository has been created.
