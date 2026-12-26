"""Grounded support tools. The model can select tools; final facts are rendered from tool output."""
import json
from datetime import datetime, timezone
import httpx
from app import config
from app.db import store
from app.location import latest, eta

async def get_order_details(order):
    return {"status": order["status"], "paid": order["paid"], "assigned": bool(order["rider_id"])}

async def get_tracking(order):
    loc = await latest(order["rider_id"])
    return {"rider_online": bool(loc), "location": loc, "eta_minutes": eta(order,loc)}

async def classify_delay(order):
    status=order["status"]
    if status in ("CANCELLED","DELIVERED"):
        return "NONE"
    if not order["paid"]:
        return "PAYMENT_PENDING"
    if status=="READY" and not order["rider_id"]:
        expired=await store.pool.fetchval("SELECT count(*) FROM offers WHERE order_id=$1 AND status='EXPIRED'",order["id"])
        return "OFFER_TIMEOUT" if expired else "RIDER_ASSIGNMENT_PENDING"
    if order["rider_id"] and not await latest(order["rider_id"]):
        return "RIDER_OFFLINE"
    if status=="ACCEPTED" and (datetime.now(timezone.utc)-order["updated_at"]).total_seconds()>1200:
        return "RESTAURANT_DELAY"
    if status=="PICKED_UP" and order["picked_up_at"] and (datetime.now(timezone.utc)-order["picked_up_at"]).total_seconds()>3600:
        return "DELIVERY_DELAY"
    return "UNKNOWN"

TOOLS = {"get_order_details":get_order_details,"get_tracking":get_tracking,"classify_delay":classify_delay}
async def answer(order, question):
    # Only these tools may run, and their order is supplied by the authenticated server.
    selected=[]
    if config.OPENAI_API_KEY:
        try:
            tools=[{"type":"function","function":{"name":n,"description":d,"parameters":{"type":"object","properties":{},"additionalProperties":False}}}
                for n,d in [("get_order_details","Read authoritative order status and payment"),("get_tracking","Read latest rider location and ETA"),("classify_delay","Classify delay using operational evidence")]]
            async with httpx.AsyncClient(timeout=6) as client:
                resp=await client.post("https://api.openai.com/v1/chat/completions",
                    headers={"Authorization":"Bearer "+config.OPENAI_API_KEY},
                    json={"model":config.OPENAI_MODEL,"messages":[{"role":"system","content":"Choose tools needed for the order support question. Never assert facts or request another order."},{"role":"user","content":question}],
                        "tools":tools,"tool_choice":"required"})
                resp.raise_for_status()
                selected=[c["function"]["name"] for c in resp.json()["choices"][0]["message"].get("tool_calls",[]) if c["function"]["name"] in TOOLS]
        except Exception:
            selected=[]
    # Always collect mandatory evidence, even when the model is unavailable.
    names=list(dict.fromkeys(selected+list(TOOLS)))
    facts={name:await TOOLS[name](order) for name in names}
    details=facts["get_order_details"]; track=facts["get_tracking"]; reason=facts["classify_delay"]
    lines={"PLACED":"Your order has been placed.", "ACCEPTED":"The restaurant has accepted your order and is preparing it.",
        "READY":"Your food is ready.", "PICKED_UP":"Your rider has picked up your order.", "DELIVERED":"Your order has been delivered.", "CANCELLED":"Your order has been cancelled."}
    reasons={"PAYMENT_PENDING":"Payment has not succeeded yet.","RIDER_ASSIGNMENT_PENDING":"A rider has not accepted an offer yet.",
        "OFFER_TIMEOUT":"At least one rider offer has expired and dispatch is retrying.","RIDER_OFFLINE":"The assigned rider has not sent a location in the past 60 seconds.",
        "RESTAURANT_DELAY":"The order has been in preparation for over 20 minutes.","DELIVERY_DELAY":"The order has been in delivery for over an hour.",
        "UNKNOWN":"No specific delay cause is confirmed.","NONE":""}
    text=lines[details["status"]]
    if details["assigned"] and details["status"]=="READY":
        text+=" A rider is assigned."
    if track["eta_minutes"] is not None and details["status"]!="DELIVERED":
        text+=f' Estimated arrival: {track["eta_minutes"]} minutes (approximate).'
    if reasons[reason]:
        text+=" "+reasons[reason]
    return {"answer":text,"order_status":details["status"],"delay_reason":reason,"eta_minutes":track["eta_minutes"],
        "source":"order_tools","mode":"llm_tool_selection" if selected else "deterministic_fallback","tools_used":names}
