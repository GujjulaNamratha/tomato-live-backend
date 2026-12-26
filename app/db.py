from pathlib import Path
import asyncpg
import redis.asyncio as redis
from app import config

class Store:
    pool = None
    redis = None

    async def start(self):
        url = config.DATABASE_URL.replace("postgresql+asyncpg://", "postgresql://", 1)
        self.pool = await asyncpg.create_pool(url, min_size=2, max_size=20)
        self.redis = redis.from_url(config.REDIS_URL, decode_responses=True)
        await self.redis.ping()
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("SELECT pg_advisory_xact_lock(805124)")
                await conn.execute(Path(__file__).with_name("schema.sql").read_text())

    async def close(self):
        if self.redis:
            await self.redis.aclose()
        if self.pool:
            await self.pool.close()

store = Store()

async def enqueue(conn, order_id, delay=0, offer_id=None):
    await conn.execute(
        "INSERT INTO dispatch_jobs(order_id,offer_id,due_at) VALUES($1,$2,clock_timestamp()+$3*interval '1 second')",
        order_id, offer_id, float(delay))
