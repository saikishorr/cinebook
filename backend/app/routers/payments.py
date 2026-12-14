"""Payment endpoints: start a Razorpay payment, and receive its result.

POST /bookings/{ref}/payment          the customer's browser asks for a payment page
GET  /payments/razorpay/callback      Razorpay sends the customer's browser back here after paying
POST /payments/razorpay/webhook       Razorpay's server-to-server notification (optional; event payment_link.paid)
GET  /payments/test/{txnid}            the built-in test payment page's details (LOCAL_TEST mode)
POST /payments/test/{txnid}/complete   the outcome chosen on that page
The Razorpay endpoints need a valid Razorpay signature, and the result is then read back from Razorpay's API; the test page needs the payment's secret token.
"""
import json
import logging
from datetime import datetime
from decimal import Decimal
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse
from psycopg import Connection
from pydantic import BaseModel

from app import payments, razorpay
from app.config import settings
from app.routers.bookings import _local
from app.db import get_connection
from app.razorpay import GatewayError
from app.ratelimit import SlidingWindowLimiter, client_key
from app.user_auth import optional_user

router = APIRouter(tags=["payments"])
logger = logging.getLogger(__name__)
start_limiter = SlidingWindowLimiter(10, 10 * 60)
MAX_BODY_BYTES = 64 * 1024


class PaymentStart(BaseModel):
    payment_url: str
    txnid: str


class TestPayment(BaseModel):
    txnid: str
    status: Literal["INITIATED", "SUCCESS", "FAILED"]
    amount: Decimal
    booking_ref: str
    booking_status: str
    payment_expires_at: datetime | None
    movie_title: str
    cinema_name: str
    start_time: datetime


class TestOutcome(BaseModel):
    token: str
    outcome: Literal["success", "failure", "cancelled"]


class TestOutcomeResult(BaseModel):
    booking_ref: str
    payment: Literal["success", "failed"]


@router.post("/bookings/{booking_ref}/payment", response_model=PaymentStart)
def start_payment(booking_ref: str, request: Request, user=Depends(optional_user),
                  connection: Connection = Depends(get_connection)):
    if not start_limiter.allow(f"{client_key(request)}:{user['id'] if user else ''}"):
        raise HTTPException(status_code=429, detail="Too many payment attempts. Please wait a few minutes.")
    if user is not None and user["is_blocked"]:
        raise HTTPException(status_code=403, detail="This account has been blocked. Please contact CineBook support.")
    return payments.start_payment(connection, booking_ref, user)


@router.get("/payments/razorpay/callback", include_in_schema=False)
async def razorpay_callback(request: Request):
    params = dict(request.query_params)
    booking_ref = await run_in_threadpool(payments.apply_callback, params)
    if booking_ref is None:
        return PlainTextResponse("This payment response could not be verified.", status_code=400)
    outcome = "success" if params.get("razorpay_payment_link_status") == "paid" else "failed"
    site = settings.public_site_url.rstrip("/")
    return RedirectResponse(f"{site}/booking/{quote(booking_ref)}?payment={outcome}", status_code=303)


@router.post("/payments/razorpay/webhook", include_in_schema=False)
async def razorpay_webhook(request: Request):
    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="Payment notification too large")
    if not razorpay.verify_webhook(body, request.headers.get("X-Razorpay-Signature")):
        return JSONResponse({"status": "rejected"}, status_code=400)
    try:
        event = json.loads(body)
        link_id = event["payload"]["payment_link"]["entity"]["id"]
    except (ValueError, KeyError, TypeError):
        return {"status": "ignored"}            # an event about something other than a payment link
    try:
        booking_ref = await run_in_threadpool(payments.apply_link, str(link_id))
    except GatewayError:
        return JSONResponse({"status": "retry"}, status_code=503)   # Razorpay retries the webhook
    return {"status": "ok" if booking_ref else "ignored"}


@router.get("/payments/test/{txnid}", response_model=TestPayment)
def test_payment(txnid: str, token: str = "", connection: Connection = Depends(get_connection)):
    row = payments.test_payment_details(connection, txnid, token)
    return {**row, "payment_expires_at": _local(row["payment_expires_at"]), "start_time": _local(row["start_time"])}


@router.post("/payments/test/{txnid}/complete", response_model=TestOutcomeResult)
def complete_test_payment(txnid: str, body: TestOutcome, connection: Connection = Depends(get_connection)):
    return payments.complete_test_payment(connection, txnid, body.token, body.outcome)
