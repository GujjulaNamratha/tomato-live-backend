import hashlib, hmac, secrets, time
import jwt
from fastapi import HTTPException, Depends
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from app import config
from app.db import store

bearer = HTTPBearer(auto_error=False)

def fail(status, code, message):
    raise HTTPException(status, detail={"code":code,"message":message})

def token(actor_id, role):
    return jwt.encode({"sub":actor_id,"role":role,"iat":int(time.time()),"exp":int(time.time())+86400},config.JWT_SECRET,algorithm="HS256")

async def actor(auth: HTTPAuthorizationCredentials | None=Depends(bearer)):
    if not auth:
        fail(401,"AUTH_REQUIRED","Bearer token required")
    try:
        claims = jwt.decode(auth.credentials, config.JWT_SECRET, algorithms=["HS256"], options={"require":["sub","role","exp"]})
    except jwt.PyJWTError:
        fail(401,"INVALID_TOKEN","Invalid or expired token")
    user = await store.pool.fetchrow("SELECT * FROM actors WHERE id=$1",claims["sub"])
    if not user or user["role"] != claims["role"]:
        fail(401,"INVALID_TOKEN","Unknown actor")
    return user

def require(user, *roles):
    if user["role"] not in roles:
        fail(403,"FORBIDDEN","Role not permitted")

def owner(user, order):
    if user["role"] == "admin":
        return
    if user["id"] not in (order["customer_id"],order["restaurant_id"],order["rider_id"]):
        fail(403,"FORBIDDEN","Order belongs to another actor")

def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    return salt+":"+hashlib.pbkdf2_hmac("sha256",password.encode(),bytes.fromhex(salt),300000).hex()

def verify_password(password, stored):
    return bool(stored) and hmac.compare_digest(password_hash(password,stored.split(":")[0]),stored)

def verify_signature(raw, header, secret):
    try:
        parts = dict(x.split("=",1) for x in header.split(","))
        t, sig = parts["t"], parts["v1"]
        if abs(time.time()-int(t)) > 300:
            return False
        expected = hmac.new(secret.encode(),t.encode()+b"."+raw,hashlib.sha256).hexdigest()
        return hmac.compare_digest(expected,sig)
    except (ValueError, KeyError, TypeError, AttributeError):
        return False
