"""Durable delayed-job queue in PostgreSQL. No dispatch runs in an HTTP request."""
import asyncio, logging, uuid
from app.db import store, enqueue
from app.location import nearest, latest
from app import config

log = logging.getLogger(__name__)

async def process_one():
    async with store.pool.acquire() as conn:
        async with conn.transaction():
            job = await conn.fetchrow("""SELECT * FROM dispatch_jobs
                WHERE due_at <= clock_timestamp() ORDER BY due_at,id
                FOR UPDATE SKIP LOCKED LIMIT 1""")
            if not job:
                return False
            order = await conn.fetchrow("SELECT * FROM orders WHERE id=$1 FOR UPDATE", job["order_id"])
            if job["offer_id"]:
                offer = await conn.fetchrow("SELECT * FROM offers WHERE id=$1", job["offer_id"])
                if offer and offer["status"] == "PENDING":
                    expired = await conn.fetchval("SELECT $1 <= clock_timestamp()", offer["expires_at"])
                    if not expired:
                        await conn.execute("UPDATE dispatch_jobs SET due_at=$2 WHERE id=$1", job["id"], offer["expires_at"])
                        return True
                    await conn.execute("UPDATE actors SET reserved=reserved-1 WHERE id=$1", offer["rider_id"])
                    await conn.execute("UPDATE offers SET status='EXPIRED' WHERE id=$1", offer["id"])
            if order["status"] == "READY" and not order["rider_id"]:
                pending = await conn.fetchval("SELECT EXISTS(SELECT 1 FROM offers WHERE order_id=$1 AND status='PENDING')", order["id"])
                if not pending:
                    candidates = await nearest(order["pickup_lat"], order["pickup_lng"])
                    # Avoid immediately reoffering to a rider who just timed out.
                    attempted = set(await conn.fetchval("""SELECT coalesce(array_agg(rider_id),ARRAY[]::text[])
                        FROM offers WHERE order_id=$1 AND status='EXPIRED'
                        AND expires_at > clock_timestamp()-interval '60 seconds'""", order["id"]))
                    for rider_id in candidates:
                        if rider_id in attempted:
                            continue
                        rider = await conn.fetchrow("""SELECT * FROM actors WHERE id=$1 AND role='rider'
                            AND active+reserved<capacity FOR UPDATE SKIP LOCKED""", rider_id)
                        if not rider or not await latest(rider_id):
                            continue
                        offer_id = str(uuid.uuid4())
                        await conn.execute("UPDATE actors SET reserved=reserved+1 WHERE id=$1", rider_id)
                        expires = await conn.fetchval("""INSERT INTO offers(id,order_id,rider_id,status,expires_at)
                            VALUES($1,$2,$3,'PENDING',clock_timestamp()+$4*interval '1 second') RETURNING expires_at""",
                            offer_id, order["id"], rider_id, float(config.OFFER_SECONDS))
                        await conn.execute("INSERT INTO dispatch_jobs(order_id,offer_id,due_at) VALUES($1,$2,$3)",
                            order["id"],offer_id,expires)
                        break
                    else:
                        await enqueue(conn, order["id"], delay=2)
            await conn.execute("DELETE FROM dispatch_jobs WHERE id=$1", job["id"])
            return True

async def loop():
    while True:
        try:
            if not await process_one():
                await asyncio.sleep(.15)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Dispatch transaction rolled back; job will retry")
            await asyncio.sleep(1)

async def main():
    await store.start()
    try:
        await asyncio.gather(*(loop() for _ in range(config.WORKERS)))
    finally:
        await store.close()

if __name__ == "__main__":
    asyncio.run(main())
