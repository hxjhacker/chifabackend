from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlmodel import Session, select
from datetime import datetime, timezone

from app.config import settings
from app.db import engine
from app.models import Order
from app.services.gooli import apply_webhook
from app.services.ozonexpress import normalize_tracking_status

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])


@router.post("/gooli")
async def gooli_webhook(request: Request):
    raw = await request.body()
    signature = request.headers.get("x-webhook-signature") or request.headers.get("x-gooli-signature") or ""
    timestamp = request.headers.get("x-webhook-timestamp") or request.headers.get("x-gooli-timestamp") or request.headers.get("x-timestamp") or ""
    event_id = request.headers.get("x-webhook-id") or request.headers.get("x-request-id") or request.headers.get("x-gooli-event-id") or ""
    try:
        with Session(engine) as session:
            body = apply_webhook(session, raw, signature, timestamp, event_id)
        return JSONResponse(body, status_code=200)
    except Exception as exc:
        status = getattr(exc, "status_code", None) or 500
        detail = getattr(exc, "detail", None) or "webhook_failed"
        if status == 500:
            return JSONResponse({"ok": False, "error": "webhook_failed"}, status_code=500)
        return JSONResponse({"ok": False, "error": detail}, status_code=int(status))


@router.post("/ozonexpress")
async def ozonexpress_webhook(request: Request):
    raw = await request.body()
    try:
        payload = await request.json()
    except Exception:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}

    expected_token = str(settings.ozonexpress_webhook_token or "").strip()
    presented = (
        request.headers.get("x-ozon-token")
        or request.headers.get("x-webhook-token")
        or request.query_params.get("token")
        or str(payload.get("token") or "")
    ).strip()
    if expected_token and presented != expected_token:
        return JSONResponse({"ok": False, "error": "invalid_token"}, status_code=401)

    tracking = str(
        payload.get("tracking_number")
        or payload.get("tracking")
        or payload.get("code")
        or payload.get("TRACKING-NUMBER")
        or ""
    ).strip()
    if not tracking:
        return JSONResponse({"ok": True, "accepted": True, "matched": False}, status_code=200)
    raw_status = str(payload.get("status") or payload.get("state") or payload.get("etat") or "").strip()
    mapped = normalize_tracking_status(raw_status)

    with Session(engine) as session:
        order = session.exec(select(Order).where(Order.meta_livraison_code == tracking).limit(1)).first()
        if not order:
            order = session.exec(select(Order).where(Order.carrier_reference == tracking).limit(1)).first()
        if not order:
            return JSONResponse({"ok": True, "accepted": True, "matched": False}, status_code=200)
        order.carrier = "ozonexpress"
        order.carrier_reference = tracking[:120]
        order.carrier_status = raw_status[:50] if raw_status else order.carrier_status
        if mapped:
            order.status = mapped
            now = datetime.now(timezone.utc)
            if mapped in ("confirmed", "shipped", "out_of_zone", "delivered", "returned") and not getattr(order, "confirmed_at", None):
                order.confirmed_at = now
            if mapped in ("shipped", "out_of_zone", "delivered", "returned") and not getattr(order, "shipped_at", None):
                order.shipped_at = now
            if mapped == "delivered":
                if not getattr(order, "delivered_at", None):
                    order.delivered_at = now
                order.cancelled_at = None
            elif mapped == "cancelled":
                if not getattr(order, "cancelled_at", None):
                    order.cancelled_at = now
                order.delivered_at = None
            elif mapped in ("returned", "shipped", "out_of_zone", "confirmed"):
                order.delivered_at = None
        session.add(order)
        session.commit()
    _ = raw
    return JSONResponse({"ok": True, "accepted": True, "matched": True, "status": mapped or raw_status}, status_code=200)
