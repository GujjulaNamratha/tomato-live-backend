"""Run only against your own disposable evaluation deployment."""
import argparse, asyncio, hashlib, hmac, json, random, time, uuid
from collections import Counter
import httpx

def headers(a): return {"Authorization":"Bearer "+a["token"]}

async def payment(client,order):
    raw=json.dumps({"id":str(uuid.uuid4()),"type":"payment.succeeded","data":{"order_id":order["id"],"amount":order["total"]}},separators=(",",":")).encode()
    t=str(int(time.time()))
    sig=hmac.new(b"whsec_aiopen_r2_test",t.encode()+b"."+raw,hashlib.sha256).hexdigest()
    r=await client.post("/api/payments/webhook",content=raw,headers={"Content-Type":"application/json","X-Signature":f"t={t},v1={sig}"})
    r.raise_for_status()

async def create_ready(client,customer,restaurant,near,key=None):
    r=await client.post("/api/orders",headers={**headers(customer),"Idempotency-Key":key or str(uuid.uuid4())},
        json={"restaurant_id":restaurant["id"],"total":250,"delivery_location":{"lat":near["lat"]+.004,"lng":near["lng"]+.002}})
    r.raise_for_status(); o=r.json()
    await payment(client,o)
    for state in ("ACCEPTED","READY"):
        r=await client.post(f'/api/orders/{o["id"]}/status',json={"status":state},headers=headers(restaurant))
        r.raise_for_status()
    return o

async def run(args):
    near={"lat":17.385,"lng":78.4867}
    async with httpx.AsyncClient(base_url=args.url.rstrip("/"),timeout=30,limits=httpx.Limits(max_connections=120)) as c:
        resp=await c.post("/api/eval/actors",json={"riders":args.riders,"restaurants":5,"customers":args.orders,"near":near,"rider_capacity":2})
        resp.raise_for_status(); actors=resp.json()
        started=time.monotonic(); stop=asyncio.Event(); seen={}; available={}; violations=[]; latencies=[]; ready={}; completed=set()
        async def rider_loop(r):
            id=r["id"]; tasks={}; last_ping=0
            while not stop.is_set():
                if time.monotonic()-last_ping>=5:
                    await c.post(f"/api/riders/{id}/location",headers=headers(r),json={"lat":near["lat"]+random.uniform(-.007,.007),"lng":near["lng"]+random.uniform(-.007,.007)})
                    last_ping=time.monotonic()
                result=await c.get(f"/api/riders/{id}/offers",headers=headers(r))
                result.raise_for_status()
                for offer in result.json()["offers"]:
                    oid=offer["order_id"]
                    res=await c.post(f'/api/riders/{id}/offers/{offer["offer_id"]}/accept',headers=headers(r))
                    if res.status_code!=200: continue
                    if oid in seen and seen[oid]!=id: violations.append(("double_assignment",oid))
                    if oid in tasks or oid in completed: continue
                    seen[oid]=id; tasks[oid]=time.monotonic()
                    if oid in ready: latencies.append(time.monotonic()-ready[oid])
                    if len(tasks)>r["capacity"]: violations.append(("capacity",id))
                    res=await c.post(f"/api/orders/{oid}/status",headers=headers(r),json={"status":"PICKED_UP"})
                    res.raise_for_status()
                for oid, start in list(tasks.items()):
                    if time.monotonic()-start>=args.delivery_seconds:
                        res=await c.post(f"/api/orders/{oid}/status",headers=headers(r),json={"status":"DELIVERED"})
                        res.raise_for_status(); completed.add(oid); tasks.pop(oid)
                await asyncio.sleep(.7)
        riders=[asyncio.create_task(rider_loop(r)) for r in actors["riders"]]
        async def submit(i):
            if args.duration: await asyncio.sleep(i*args.duration/args.orders)
            o=await create_ready(c,actors["customers"][i],actors["restaurants"][i%5],near)
            ready[o["id"]]=time.monotonic()
        try:
            await asyncio.gather(*(submit(i) for i in range(args.orders)))
            deadline=time.monotonic()+args.drain
            while len(completed)<args.orders and time.monotonic()<deadline:
                for task in riders:
                    if task.done(): task.result()
                await asyncio.sleep(1)
        finally:
            stop.set()
            await asyncio.gather(*riders,return_exceptions=False)
        print(json.dumps({"orders":args.orders,"riders":args.riders,"assigned":len(seen),"delivered":len(completed),
            "violations":violations,"elapsed_seconds":round(time.monotonic()-started,2),
            "p95_ready_to_accept_seconds":round(sorted(latencies)[int(.95*(len(latencies)-1))],2) if latencies else None},indent=2))
        if violations or len(completed)!=args.orders: raise SystemExit(1)

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--url",default="http://localhost:8000")
    p.add_argument("--orders",type=int,default=200)
    p.add_argument("--riders",type=int,default=100)
    p.add_argument("--duration",type=float,default=60)
    p.add_argument("--delivery-seconds",type=float,default=3)
    p.add_argument("--drain",type=float,default=120)
    asyncio.run(run(p.parse_args()))
