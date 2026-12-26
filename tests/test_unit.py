import hashlib,hmac,time
from app.security import verify_signature
from app.location import distance, eta
from app.schemas import CreateOrder
from app.main import app

def test_hmac():
    body=b'{"id":"test"}'; t=str(int(time.time())); secret="whsec_aiopen_r2_test"
    sig=hmac.new(secret.encode(),t.encode()+b"."+body,hashlib.sha256).hexdigest()
    header=f"t={t},v1={sig}"
    assert verify_signature(body,header,secret)
    assert not verify_signature(body+b" ",header,secret)
    assert not verify_signature(body,"wrong",secret)
    stale=str(int(time.time())-301)
    assert not verify_signature(body,f"t={stale},v1="+hmac.new(secret.encode(),stale.encode()+b"."+body,hashlib.sha256).hexdigest(),secret)

def test_eta():
    assert 1.0<distance(0,0,0,.01)<1.2
    order={"status":"PICKED_UP","drop_lat":0,"drop_lng":.01}
    assert eta(order,{"lat":0,"lng":0})==4
    assert eta(order,{"lat":0,"lng":.01})==1

def test_schema():
    order=CreateOrder.model_validate({"restaurant_id":"r","items":[{"quantity":2,"price":25}],"dropoff":{"lat":17,"lng":78}})
    assert order.total==50

def test_contract():
    paths=app.openapi()["paths"]
    for p in ["/api/eval/actors","/api/orders","/api/orders/{id}/status","/api/riders/{id}/location",
        "/api/riders/{id}/offers","/api/riders/{id}/offers/{offerId}/accept","/api/orders/{id}","/api/orders/{id}/track",
        "/api/payments/webhook","/api/support/ask"]:
        assert p in paths
