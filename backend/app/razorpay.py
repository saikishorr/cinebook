"""Razorpay client: payment links, signature checks, status lookups and refunds.

CineBook uses Razorpay Payment Links: the server creates a link for the exact amount, the customer pays on
Razorpay's hosted page (UPI, cards, net banking, wallets) and Razorpay sends the browser back to our callback.

Trust rules
  * The callback's razorpay_signature is HMAC-SHA256(link_id|reference_id|status|payment_id, key secret).
  * Webhooks are signed over the raw body with the webhook secret (X-Razorpay-Signature).
  * Even after a valid signature, the result that is applied is always read back from Razorpay's API
    (fetch_link), so the amount and status come from Razorpay itself, never from the browser.
"""
import base64
import hashlib
import hmac
import json
import logging
import urllib.error
import urllib.parse
import urllib.request
from decimal import Decimal

from app.config import settings

logger = logging.getLogger(__name__)

API = "https://api.razorpay.com/v1"
SUCCESS = "success"
FAILURE = "failure"
PENDING = "pending"


class GatewayError(Exception):
    """Razorpay refused a request or could not be reached."""


def paise(amount) -> int:
    return int((Decimal(amount) * 100).quantize(Decimal("1")))


def rupees(value) -> str:
    return f"{Decimal(int(value or 0)) / 100:.2f}"


def amount_text(value) -> str:
    return f"{Decimal(value):.2f}"


def _hmac(secret: str, message: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()


def _request(method: str, path: str, body: dict | None = None, timeout: float = 20) -> dict:
    auth = base64.b64encode(f"{settings.razorpay_key_id}:{settings.razorpay_key_secret}".encode()).decode()
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(f"{API}{path}", data=data, method=method, headers={
        "Authorization": f"Basic {auth}", "Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:   # noqa: S310 - fixed https host
            raw = response.read()
    except urllib.error.HTTPError as error:
        raw = error.read()
        try:
            detail = json.loads(raw).get("error", {}).get("description") or "the request was refused"
        except (ValueError, AttributeError):
            detail = f"HTTP {error.code}"
        raise GatewayError(f"Razorpay refused the request: {str(detail)[:300]}") from error
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        raise GatewayError(f"Razorpay could not be reached: {error}") from error
    try:
        result = json.loads(raw)
    except ValueError as error:
        raise GatewayError("Razorpay sent an unreadable response") from error
    if not isinstance(result, dict):
        raise GatewayError("Razorpay sent an unexpected response")
    return result


def create_payment_link(*, reference_id: str, amount, description: str, name: str, email: str, phone: str,
                        callback_url: str, booking_ref: str) -> dict:
    """Create a payment link for exactly this amount. Returns {"id", "short_url"}."""
    result = _request("POST", "/payment_links", {
        "amount": paise(amount), "currency": "INR", "accept_partial": False,
        "reference_id": reference_id, "description": description[:2048],
        "customer": {"name": name, "email": email, "contact": phone},
        "notify": {"sms": False, "email": False}, "reminder_enable": False,
        "notes": {"booking_ref": booking_ref},
        "callback_url": callback_url, "callback_method": "get"})
    link_id, url = result.get("id"), result.get("short_url")
    if isinstance(link_id, str) and link_id.startswith("plink_") and isinstance(url, str) and url.startswith("https://"):
        return {"id": link_id, "short_url": url}
    raise GatewayError("Razorpay did not return a payment link")


def verify_callback(params: dict) -> bool:
    """True only when the callback was signed with our key secret."""
    if not settings.payments_configured:
        return False
    fields = [str(params.get(name) or "") for name in ("razorpay_payment_link_id", "razorpay_payment_link_reference_id",
                                                        "razorpay_payment_link_status", "razorpay_payment_id")]
    received = str(params.get("razorpay_signature") or "").strip().lower()
    if not received or not fields[0]:
        return False
    return hmac.compare_digest(received, _hmac(settings.razorpay_key_secret, "|".join(fields).encode("utf-8")))


def verify_webhook(body: bytes, signature: str | None) -> bool:
    secret = settings.razorpay_webhook_secret
    if not secret or not signature:
        return False
    return hmac.compare_digest(signature.strip().lower(), _hmac(secret, body))


def fetch_link(link_id: str) -> dict:
    return _request("GET", f"/payment_links/{urllib.parse.quote(link_id, safe='')}")


def link_result(link: dict) -> dict:
    """Turn a payment link from Razorpay's API into the result CineBook applies."""
    status = str(link.get("status") or "")
    paid = [p for p in (link.get("payments") or []) if isinstance(p, dict) and p.get("status") == "captured"]
    payment = paid[-1] if paid else {}
    outcome = {"paid": SUCCESS, "expired": FAILURE, "cancelled": FAILURE}.get(status, PENDING)
    return {"txnid": str(link.get("reference_id") or ""), "link_id": str(link.get("id") or ""),
            "status": outcome, "gateway_status": status,
            "amount": rupees(link.get("amount_paid")) if outcome == SUCCESS else "",
            "booking_ref": str((link.get("notes") or {}).get("booking_ref") or ""),
            "gateway_id": str(payment.get("payment_id") or payment.get("id") or ""),
            "mode": str(payment.get("method") or "")}


def refund(*, payment_id: str, amount, receipt: str) -> dict:
    """Refund a captured payment. The receipt is fixed per refund, and checked first, so a retry never pays twice."""
    existing = _request("GET", f"/payments/{urllib.parse.quote(payment_id, safe='')}/refunds")
    for item in existing.get("items") or []:
        if isinstance(item, dict) and item.get("receipt") == receipt:
            return item
    return _request("POST", f"/payments/{urllib.parse.quote(payment_id, safe='')}/refund",
                    {"amount": paise(amount), "speed": "normal", "receipt": receipt})
