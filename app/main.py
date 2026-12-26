import asyncio, hashlib, json, os, random, secrets, uuid
from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends, Header, Request, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from pydantic import ValidationError
from app import config, dispatch, support
from app.db import store, enqueue
from app.location import ping, latest, eta
from app.security import actor, require, owner, fail, token, password_hash, verify_password, verify_signature
from app.schemas import Actors, CreateOrder, ChangeStatus, Point, Payment, Ask, Register, Login

def uid():
    return str(uuid.uuid4())

@asynccontextmanager
async def lifespan(app):
    if len(config.JWT_SECRET)<32:
        raise RuntimeError("JWT_SECRET must contain at least 32 characters")
    await store.start()
    tasks=[asyncio.create_task(dispatch.loop()) for _ in range(config.WORKERS)] if config.RUN_WORKER else []
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)
        await store.close()

app=FastAPI(title="Tomato Live Backend",version="1.0.0",lifespan=lifespan,
    description="Order lifecycle, signed payments, concurrent rider dispatch and live SSE tracking.")

@app.exception_handler(StarletteHTTPException)
async def http_error(request, exc):
    detail=exc.detail if isinstance(exc.detail,dict) else {"code":"HTTP_ERROR","message":str(exc.detail)}
    return JSONResponse({"error":detail},status_code=exc.status_code,headers=exc.headers)

@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    return JSONResponse({"error":{"code":"VALIDATION_ERROR","message":"Invalid request",
        "details":[{"field":".".join(map(str,e["loc"])),"message":e["msg"]} for e in exc.errors()]}},status_code=422)

@app.exception_handler(Exception)
async def unexpected_error(request, exc):
    import logging
    logging.getLogger(__name__).exception("Unhandled request error")
    return JSONResponse({"error":{"code":"INTERNAL_ERROR","message":"Unexpected server error"}},status_code=500)

@app.get("/")
async def root():
    return {"service":"Tomato Live","docs":"/docs"}

@app.get("/health")
async def health():
    await store.pool.fetchval("SELECT 1")
    await store.redis.ping()
    return {"status":"healthy"}

def actor_json(id, role, capacity=None):
    result={"id":id,"token":token(id,role)}
    if capacity is not None:
        result["capacity"]=capacity
    return result

async def guard_limit(key, limit, seconds):
    # Atomic fixed-window counter. User-specific to avoid blocking concurrent actors.
    count=await store.redis.eval("local n=redis.call('INCR',KEYS[1]); if n==1 then redis.call('EXPIRE',KEYS[1],ARGV[1]) end; return n",1,"tomato:limit:"+key,seconds)
    if count>limit:
        fail(429,"RATE_LIMIT","Too many requests")

@app.post("/api/auth/register", status_code=201)
async def register(body:Register,request:Request):
    await guard_limit("register:"+request.client.host,40,60)
    id=uid(); loc=body.location
    hashed=await asyncio.to_thread(password_hash,body.password)
    row=await store.pool.fetchrow("""INSERT INTO actors(id,role,email,password_hash,lat,lng,capacity)
        VALUES($1,$2,$3,$4,$5,$6,$7) ON CONFLICT(email) DO NOTHING RETURNING id""",
        id,body.role,body.email.strip().lower(),hashed,loc.lat if loc else None,loc.lng if loc else None,body.capacity if body.role=="rider" else 0)
    if not row:
        fail(409,"EMAIL_EXISTS","Email already registered")
    if body.role=="rider" and loc:
        await ping(id,loc.lat,loc.lng)
    return actor_json(id,body.role,body.capacity if body.role=="rider" else None)

@app.post("/api/auth/login")
async def login(body:Login,request:Request):
    await guard_limit("login:"+request.client.host,30,60)
    row=await store.pool.fetchrow("SELECT * FROM actors WHERE email=$1",body.email.strip().lower())
    if not row or not await asyncio.to_thread(verify_password,body.password,row["password_hash"]):
        fail(401,"INVALID_CREDENTIALS","Invalid email or password")
    return actor_json(row["id"],row["role"],row["capacity"] if row["role"]=="rider" else None)

@app.post("/api/auth/admin")
async def admin(x_admin_token:str=Header(default="")):
    if not config.ADMIN_TOKEN or not secrets.compare_digest(config.ADMIN_TOKEN,x_admin_token):
        fail(403,"FORBIDDEN","Admin bootstrap token invalid or disabled")
    id=uid()
    await store.pool.execute("INSERT INTO actors(id,role) VALUES($1,'admin')",id)
    return actor_json(id,"admin")

@app.get("/api/auth/me")
async def me(user=Depends(actor)):
    return {"id":user["id"],"role":user["role"],"capacity":user["capacity"]}

@app.post("/api/eval/actors")
async def eval_actors(body:Actors):
    if not config.EVAL:
        fail(404,"NOT_FOUND","Evaluation hooks disabled")
    result={"riders":[],"restaurants":[],"customers":[]}
    rows=[]; rider_locs=[]
    for role,count in (("rider",body.riders),("restaurant",body.restaurants),("customer",body.customers)):
        for _ in range(count):
            id=uid()
            lat=max(-85.05112878,min(85.05112878,body.near.lat+random.uniform(-.003,.003)))
            lng=max(-180,min(180,body.near.lng+random.uniform(-.003,.003)))
            capacity=body.rider_capacity if role=="rider" else 0
            rows.append((id,role,lat,lng,capacity))
            result[role+"s"].append(actor_json(id,role,capacity if role=="rider" else None))
            if role=="rider":
                rider_locs.append((id,lat,lng))
    async with store.pool.acquire() as conn:
        await conn.executemany("INSERT INTO actors(id,role,lat,lng,capacity) VALUES($1,$2,$3,$4,$5)",rows)
    await asyncio.gather(*(ping(*loc) for loc in rider_locs))
    return result

def order_json(o):
    return {"id":o["id"],"status":o["status"],"total":float(o["total"]),
        "customer_id":o["customer_id"],"restaurant_id":o["restaurant_id"],"rider_id":o["rider_id"],
        "payment_status":"SUCCEEDED" if o["paid"] else "PENDING","refund_required":o["refund_required"],
        "pickup_location":{"lat":o["pickup_lat"],"lng":o["pickup_lng"]},
        "delivery_location":{"lat":o["drop_lat"],"lng":o["drop_lng"]},
        "created_at":o["created_at"].isoformat(),"updated_at":o["updated_at"].isoformat()}

async def fetch_order(id, user):
    o=await store.pool.fetchrow("SELECT * FROM orders WHERE id=$1",id)
    if not o:
        fail(404,"ORDER_NOT_FOUND","Order not found")
    owner(user,o)
    return o

@app.post("/api/orders",status_code=201)
async def create_order(body:CreateOrder,idempotency_key:str=Header(...,min_length=1,max_length=200),user=Depends(actor)):
    require(user,"customer")
    await guard_limit("orders:"+user["id"],300,60)
    rest=await store.pool.fetchrow("SELECT * FROM actors WHERE id=$1 AND role='restaurant'",body.restaurant_id)
    if not rest:
        fail(404,"RESTAURANT_NOT_FOUND","Restaurant not found")
    if not body.pickup_location and rest["lat"] is None:
        fail(422,"PICKUP_REQUIRED","Provide pickup location")
    pickup=body.pickup_location or Point(lat=rest["lat"],lng=rest["lng"])
    if not body.delivery_location and user["lat"] is None:
        fail(422,"DELIVERY_REQUIRED","Provide delivery location")
    drop=body.delivery_location or Point(lat=user["lat"],lng=user["lng"])
    digest=hashlib.sha256(json.dumps({"restaurant":body.restaurant_id,"total":str(body.total.normalize()),
        "items":[i.model_dump(mode="json") for i in body.items],"pickup":pickup.model_dump(),"drop":drop.model_dump()},
        sort_keys=True).encode()).hexdigest()
    async with store.pool.acquire() as conn:
        async with conn.transaction():
            o=await conn.fetchrow("""INSERT INTO orders(id,customer_id,restaurant_id,total,pickup_lat,pickup_lng,drop_lat,drop_lng,items,idem_key,request_hash)
                VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9::jsonb,$10,$11)
                ON CONFLICT(customer_id,idem_key) DO NOTHING RETURNING *""",
                uid(),user["id"],body.restaurant_id,body.total,pickup.lat,pickup.lng,drop.lat,drop.lng,
                json.dumps([i.model_dump(mode="json") for i in body.items]),idempotency_key,digest)
            if not o:
                o=await conn.fetchrow("SELECT * FROM orders WHERE customer_id=$1 AND idem_key=$2",user["id"],idempotency_key)
                if o["request_hash"]!=digest:
                    fail(409,"IDEMPOTENCY_CONFLICT","Key already used with a different order")
                return JSONResponse(order_json(o),status_code=200)
    return order_json(o)

@app.get("/api/orders/{id}")
async def get_order(id:str,user=Depends(actor)):
    return order_json(await fetch_order(id,user))

@app.post("/api/orders/{id}/status")
async def change_status(id:str,body:ChangeStatus,user=Depends(actor)):
    async with store.pool.acquire() as conn:
        async with conn.transaction():
            o=await conn.fetchrow("SELECT * FROM orders WHERE id=$1 FOR UPDATE",id)
            if not o:
                fail(404,"ORDER_NOT_FOUND","Order not found")
            owner(user,o)
            role=user["role"]; target=body.status; current=o["status"]
            permitted={"ACCEPTED":("restaurant","admin"),"READY":("restaurant","admin"),
                "PICKED_UP":("rider","admin"),"DELIVERED":("rider","admin"),"CANCELLED":("customer","restaurant","admin")}
            if role not in permitted.get(target,()):
                fail(403,"FORBIDDEN","Role cannot set requested status")
            if current==target:
                return order_json(o)
            legal={"PLACED":{"ACCEPTED","CANCELLED"},"ACCEPTED":{"READY","CANCELLED"},
                "READY":{"PICKED_UP","CANCELLED"},"PICKED_UP":{"DELIVERED"}}
            if target not in legal.get(current,set()):
                fail(409,"INVALID_TRANSITION",f"Cannot change {current} to {target}")
            if target=="ACCEPTED" and not o["paid"]:
                fail(409,"PAYMENT_REQUIRED","Payment has not succeeded")
            if target=="PICKED_UP" and not o["rider_id"]:
                fail(409,"RIDER_REQUIRED","No rider assigned")
            if target=="CANCELLED":
                if role=="customer" and current!="PLACED":
                    fail(403,"CANCELLATION_FORBIDDEN","Customer cancellation is only allowed before acceptance")
                offer=await conn.fetchrow("SELECT * FROM offers WHERE order_id=$1 AND status='PENDING'",id)
                if offer:
                    await conn.execute("UPDATE actors SET reserved=reserved-1 WHERE id=$1",offer["rider_id"])
                    await conn.execute("UPDATE offers SET status='CANCELLED' WHERE id=$1",offer["id"])
                if o["rider_id"]:
                    await conn.execute("UPDATE actors SET active=active-1 WHERE id=$1",o["rider_id"])
            if target=="DELIVERED":
                await conn.execute("UPDATE actors SET active=active-1 WHERE id=$1",o["rider_id"])
            o=await conn.fetchrow("""UPDATE orders SET status=$2,updated_at=clock_timestamp(),
                ready_at=CASE WHEN $2='READY' THEN clock_timestamp() ELSE ready_at END,
                picked_up_at=CASE WHEN $2='PICKED_UP' THEN clock_timestamp() ELSE picked_up_at END,
                refund_required=CASE WHEN $2='CANCELLED' AND paid THEN true ELSE refund_required END
                WHERE id=$1 RETURNING *""",id,target)
            if target=="READY":
                await enqueue(conn,id)
    return order_json(o)

@app.post("/api/payments/webhook", openapi_extra={"requestBody":{"required":True,"content":{"application/json":{"example":{"id":"evt_123","type":"payment.succeeded","data":{"order_id":"ORDER_ID","amount":250}}}}}})
async def payment(request:Request,x_signature:str=Header(default="")):
    raw=await request.body()
    if not verify_signature(raw,x_signature,config.WEBHOOK_SECRET):
        fail(401,"INVALID_SIGNATURE","Invalid or stale webhook signature")
    try:
        body=Payment.model_validate_json(raw)
    except ValidationError:
        fail(422,"INVALID_PAYMENT","Invalid payment payload")
    digest=hashlib.sha256(raw).hexdigest()
    async with store.pool.acquire() as conn:
        async with conn.transaction():
            o=await conn.fetchrow("SELECT * FROM orders WHERE id=$1 FOR UPDATE",body.data.order_id)
            if not o:
                fail(404,"ORDER_NOT_FOUND","Unknown payment order")
            prior=await conn.fetchrow("SELECT * FROM payments WHERE id=$1",body.id)
            if prior:
                if prior["payload_hash"]!=digest:
                    fail(409,"EVENT_CONFLICT","Event ID reused with different payload")
                return {"status":"duplicate","processed":False}
            if body.data.amount!=o["total"]:
                fail(409,"AMOUNT_MISMATCH","Payment amount differs from order total")
            if o["status"]=="CANCELLED":
                fail(409,"ORDER_CANCELLED","Cannot pay cancelled order")
            inserted=await conn.fetchval("""INSERT INTO payments(id,order_id,amount,payload_hash)
                VALUES($1,$2,$3,$4) ON CONFLICT(id) DO NOTHING RETURNING id""",body.id,o["id"],body.data.amount,digest)
            if not inserted:
                fail(409,"EVENT_CONFLICT","Event ID already used")
            await conn.execute("UPDATE orders SET paid=true WHERE id=$1",o["id"])
    return {"status":"ok","processed":True}

def rider_access(id,user):
    require(user,"rider","admin")
    if user["role"]!="admin" and user["id"]!=id:
        fail(403,"FORBIDDEN","Rider ID mismatch")

@app.post("/api/riders/{id}/location")
async def rider_location(id:str,body:Point,user=Depends(actor)):
    rider_access(id,user)
    if user["role"]=="admin" and not await store.pool.fetchval("SELECT EXISTS(SELECT 1 FROM actors WHERE id=$1 AND role='rider')",id):
        fail(404,"RIDER_NOT_FOUND","Rider not found")
    await guard_limit("location:"+id,120,60)
    await ping(id,body.lat,body.lng)
    return {"status":"updated"}

@app.get("/api/riders/{id}/offers")
async def offers(id:str,user=Depends(actor)):
    rider_access(id,user)
    rows=await store.pool.fetch("""SELECT id AS offer_id,order_id,expires_at FROM offers
        WHERE rider_id=$1 AND status='PENDING' AND expires_at>clock_timestamp() ORDER BY created_at""",id)
    return {"offers":[{"offer_id":r["offer_id"],"order_id":r["order_id"],"expires_at":r["expires_at"].isoformat()} for r in rows]}

@app.post("/api/riders/{id}/offers/{offerId}/accept")
async def accept(id:str,offerId:str,user=Depends(actor)):
    rider_access(id,user)
    async with store.pool.acquire() as conn:
        async with conn.transaction():
            found=await conn.fetchrow("SELECT * FROM offers WHERE id=$1 AND rider_id=$2",offerId,id)
            if not found:
                fail(404,"OFFER_NOT_FOUND","Offer not found")
            o=await conn.fetchrow("SELECT * FROM orders WHERE id=$1 FOR UPDATE",found["order_id"])
            offer=await conn.fetchrow("SELECT * FROM offers WHERE id=$1",offerId)
            if offer["status"]=="ACCEPTED" and o["rider_id"]==id and o["status"]!="CANCELLED":
                return order_json(o)
            if offer["status"]!="PENDING" or await conn.fetchval("SELECT $1 <= clock_timestamp()",offer["expires_at"]):
                fail(409,"OFFER_EXPIRED","Offer is no longer valid")
            if o["status"]!="READY" or o["rider_id"]:
                fail(409,"ORDER_UNAVAILABLE","Order cannot be assigned")
            rider=await conn.fetchrow("SELECT * FROM actors WHERE id=$1 FOR UPDATE",id)
            if not rider or rider["reserved"]<1 or not await latest(id):
                fail(409,"RIDER_UNAVAILABLE","Rider has no reservation or is offline")
            # Recheck after waiting on rider lock; time may have elapsed.
            if await conn.fetchval("SELECT $1 <= clock_timestamp()",offer["expires_at"]):
                fail(409,"OFFER_EXPIRED","Offer is no longer valid")
            await conn.execute("UPDATE actors SET reserved=reserved-1,active=active+1 WHERE id=$1",id)
            await conn.execute("UPDATE offers SET status='ACCEPTED' WHERE id=$1",offerId)
            o=await conn.fetchrow("UPDATE orders SET rider_id=$2,assigned_at=clock_timestamp(),updated_at=clock_timestamp() WHERE id=$1 RETURNING *",o["id"],id)
    return order_json(o)

@app.get("/api/orders/{id}/track",responses={200:{"content":{"text/event-stream":{}}}})
async def track(id:str,request:Request,user=Depends(actor)):
    await fetch_order(id,user)
    async def events():
        previous=None; ticks=0
        while not await request.is_disconnected():
            o=await store.pool.fetchrow("SELECT * FROM orders WHERE id=$1",id)
            loc=await latest(o["rider_id"])
            data={"order_id":id,"status":o["status"],"rider_id":o["rider_id"],
                "location":loc,"lat":loc["lat"] if loc else None,"lng":loc["lng"] if loc else None,"eta_minutes":eta(o,loc)}
            value=json.dumps(data)
            if value!=previous:
                yield f"event: tracking\ndata: {value}\n\n"
                previous=value
            elif ticks%15==0:
                yield ": heartbeat\n\n"
            if o["status"] in ("DELIVERED","CANCELLED"):
                break
            ticks+=1
            await asyncio.sleep(1)
    return StreamingResponse(events(),media_type="text/event-stream",headers={"Cache-Control":"no-cache","X-Accel-Buffering":"no"})

@app.post("/api/support/ask")
async def ask(body:Ask,user=Depends(actor)):
    require(user,"customer","admin")
    await guard_limit("support:"+user["id"],60,60)
    return await support.answer(await fetch_order(body.order_id,user),body.question)
