"""Live integration tests: set TEST_BASE_URL to opt in."""
import asyncio, os, uuid
import httpx, pytest
from scripts.simulator import headers,payment,create_ready

URL=os.getenv("TEST_BASE_URL")
pytestmark=pytest.mark.skipif(not URL,reason="Set TEST_BASE_URL to live API")
NEAR={"lat":17.385,"lng":78.4867}

@pytest.mark.asyncio
async def test_lifecycle_and_races():
    async with httpx.AsyncClient(base_url=URL,timeout=20) as c:
        a=(await c.post("/api/eval/actors",json={"riders":1,"restaurants":1,"customers":2,"near":NEAR,"rider_capacity":1})).json()
        rider=a["riders"][0]; restaurant=a["restaurants"][0]; customer=a["customers"][0]
        key=str(uuid.uuid4()); body={"restaurant_id":restaurant["id"],"total":250,"delivery_location":NEAR}
        async def create():
            r=await c.post("/api/orders",headers={**headers(customer),"Idempotency-Key":key},json=body)
            r.raise_for_status(); return r.json()
        results=await asyncio.gather(*(create() for _ in range(15)))
        assert len({r["id"] for r in results})==1
        o=results[0]; oid=o["id"]
        async def status(order_id,state,user):
            return await c.post(f"/api/orders/{order_id}/status",headers=headers(user),json={"status":state})
        assert (await status(oid,"ACCEPTED",restaurant)).status_code==409
        assert (await c.get(f"/api/orders/{oid}",headers=headers(a["customers"][1]))).status_code==403
        assert (await c.post("/api/payments/webhook",json={},headers={"X-Signature":"invalid"})).status_code==401
        await payment(c,o)
        assert (await status(oid,"ACCEPTED",restaurant)).status_code==200
        assert (await status(oid,"READY",restaurant)).status_code==200
        second=await create_ready(c,a["customers"][1],restaurant,NEAR)
        async def wait_offers():
            for _ in range(50):
                r=await c.get(f'/api/riders/{rider["id"]}/offers',headers=headers(rider))
                r.raise_for_status()
                offers=r.json()["offers"]
                if offers: return offers
                await asyncio.sleep(.2)
            pytest.fail("No rider offer")
        offers=await wait_offers()
        assert len(offers)==1
        offer=offers[0]
        path=f'/api/riders/{rider["id"]}/offers/{offer["offer_id"]}/accept'
        accepted=await asyncio.gather(*(c.post(path,headers=headers(rider)) for _ in range(12)))
        assert all(r.status_code==200 for r in accepted)
        assert all(r.json()["rider_id"]==rider["id"] for r in accepted)
        assert not (await c.get(f'/api/riders/{rider["id"]}/offers',headers=headers(rider))).json()["offers"]
        assigned=offer["order_id"]
        assert (await status(assigned,"PICKED_UP",rider)).status_code==200
        assert (await status(assigned,"DELIVERED",rider)).status_code==200
        offers=await wait_offers()
        assert len(offers)==1 and offers[0]["order_id"]!=assigned

@pytest.mark.asyncio
async def test_expired_offer():
    async with httpx.AsyncClient(base_url=URL,timeout=15) as c:
        # Separate area to avoid competing riders created by other tests.
        near={"lat":12.9,"lng":77.5}
        a=(await c.post("/api/eval/actors",json={"riders":2,"restaurants":1,"customers":1,"near":near,"rider_capacity":1})).json()
        o=await create_ready(c,a["customers"][0],a["restaurants"][0],near)
        async def find():
            for r in a["riders"]:
                res=await c.get(f'/api/riders/{r["id"]}/offers',headers=headers(r))
                for offer in res.json()["offers"]:
                    if offer["order_id"]==o["id"]: return r,offer
        found=None
        for _ in range(50):
            found=await find()
            if found: break
            await asyncio.sleep(.2)
        assert found
        rider,offer=found
        await asyncio.sleep(31)
        late=await c.post(f'/api/riders/{rider["id"]}/offers/{offer["offer_id"]}/accept',headers=headers(rider))
        assert late.status_code==409
        next_offer=await find()
        assert next_offer and next_offer[0]["id"]!=rider["id"]
