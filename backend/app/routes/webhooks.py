"""POST /api/webhooks/github: public endpoint, protected by the HMAC signature, fail-closed without a secret."""
import json
import os

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from app.indexing import webhooks
from database.connection import SessionLocal

router = APIRouter(prefix="/api/webhooks", tags=["Webhooks"])


def _process(delivery_id: str, event: str, body: bytes, payload: dict) -> dict:
    with SessionLocal() as db:
        try:
            return webhooks.handle_delivery(db, delivery_id=delivery_id, event=event, body=body, payload=payload)
        except Exception:
            db.rollback()
            raise


@router.post("/github", status_code=202)
async def github_webhook(request: Request):
    secret = os.getenv("GITHUB_WEBHOOK_SECRET", "")
    if not secret:
        raise HTTPException(status_code=503, detail="webhook secret is not configured")
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > webhooks.MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="payload too large")
    body = await request.body()
    if len(body) > webhooks.MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="payload too large")
    if not webhooks.verify_signature(secret, body, request.headers.get("x-hub-signature-256")):
        raise HTTPException(status_code=401, detail="invalid signature")
    delivery_id = request.headers.get("x-github-delivery")
    event = request.headers.get("x-github-event")
    if not delivery_id or not event:
        raise HTTPException(status_code=400, detail="missing delivery headers")
    try:
        payload = json.loads(body)
    except ValueError:
        raise HTTPException(status_code=400, detail="payload is not JSON")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="payload must be an object")
    return await run_in_threadpool(_process, delivery_id, event, body, payload)
