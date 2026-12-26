import json, math, time
from app.db import store
from app import config

GEO = "tomato:riders:geo"

def heartbeat(rider):
    return f"tomato:rider:{rider}:live"

async def ping(rider, lat, lng):
    data = {"lat": lat, "lng": lng, "timestamp": time.time()}
    async with store.redis.pipeline(transaction=True) as pipe:
        pipe.geoadd(GEO, (lng, lat, rider))
        pipe.set(heartbeat(rider), json.dumps(data), ex=config.OFFLINE_SECONDS)
        await pipe.execute()
    return data

async def latest(rider):
    if not rider:
        return None
    raw = await store.redis.get(heartbeat(rider))
    return json.loads(raw) if raw else None

async def nearest(lat, lng):
    ids = await store.redis.geosearch(GEO, longitude=lng, latitude=lat,
        radius=config.RADIUS_KM, unit="km", sort="ASC")
    if not ids:
        return []
    live = await store.redis.mget([heartbeat(i) for i in ids])
    # Remove stale members without racing a new ping: check TTL key in Redis atomically.
    stale=[r for r,value in zip(ids,live) if not value]
    if stale:
        async with store.redis.pipeline(transaction=False) as pipe:
            for r in stale:
                pipe.eval("if redis.call('EXISTS',KEYS[1])==0 then return redis.call('ZREM',KEYS[2],ARGV[1]) end; return 0",2,heartbeat(r),GEO,r)
            await pipe.execute()
    return [r for r, value in zip(ids, live) if value]

def distance(lat1, lng1, lat2, lng2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2-p1)/2)**2 + math.cos(p1)*math.cos(p2)*math.sin(math.radians(lng2-lng1)/2)**2
    return 6371*2*math.asin(math.sqrt(min(1, a)))

def eta(order, loc):
    if order["status"] == "DELIVERED":
        return 0
    if not loc or order["status"] == "CANCELLED":
        return None
    if order["status"] == "PICKED_UP":
        km = distance(loc["lat"],loc["lng"],order["drop_lat"],order["drop_lng"])
        wait = 0
    else:
        km = distance(loc["lat"],loc["lng"],order["pickup_lat"],order["pickup_lng"])
        km += distance(order["pickup_lat"],order["pickup_lng"],order["drop_lat"],order["drop_lng"])
        wait = 2
    return max(1, math.ceil(km*1.3/25*60 + wait))
