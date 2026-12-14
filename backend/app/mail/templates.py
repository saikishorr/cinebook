"""Email templates: each returns (subject, html, text, attachments).

The HTML is table-based with inline styles (what Gmail, Outlook and phone mail apps render reliably),
600px wide on a desktop and full width on a phone. Every email has a plain-text part with the same facts.
All customer and venue text is HTML-escaped.
"""
import base64
import io
from decimal import Decimal
from html import escape
from zoneinfo import ZoneInfo

from app.config import settings

BRAND = "#e11d48"
INK = "#111827"
MUTED = "#6b7280"


def _e(value) -> str:
    return escape("" if value is None else str(value))


def _money(value) -> str:
    return f"INR {Decimal(value):.2f}"


def _when(value) -> str:
    return value.astimezone(ZoneInfo(settings.app_timezone)).strftime("%a %d %b %Y, %I:%M %p")


def _site(path="") -> str:
    return settings.public_site_url.rstrip("/") + path


def layout(title: str, preheader: str, body_html: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="light"><title>{_e(title)}</title>
<style>@media (max-width:620px){{.card{{width:100%!important;border-radius:0!important}}.pad{{padding:20px!important}}
.stack td{{display:block!important;width:100%!important;text-align:left!important}}}}</style></head>
<body style="margin:0;padding:0;background:#f3f4f6;font-family:Segoe UI,Helvetica,Arial,sans-serif;color:{INK}">
<span style="display:none!important;max-height:0;overflow:hidden;opacity:0">{_e(preheader)}</span>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="background:#f3f4f6"><tr><td align="center" style="padding:24px 8px">
<table role="presentation" class="card" width="600" cellpadding="0" cellspacing="0" style="width:600px;max-width:600px;background:#ffffff;border-radius:12px;overflow:hidden">
<tr><td style="background:{INK};padding:18px 28px"><span style="color:#ffffff;font-size:20px;font-weight:700;letter-spacing:.5px">Cine<span style="color:{BRAND}">Book</span></span></td></tr>
<tr><td class="pad" style="padding:28px">
<h1 style="margin:0 0 16px;font-size:22px;line-height:1.3">{_e(title)}</h1>
{body_html}
</td></tr>
<tr><td style="padding:18px 28px;background:#f9fafb;color:{MUTED};font-size:12px;line-height:1.5">
This email was sent by CineBook. Need help? Visit <a href="{_e(_site('/help'))}" style="color:{MUTED}">{_e(_site('/help'))}</a>.
</td></tr></table></td></tr></table></body></html>"""


def p(text_html: str) -> str:
    return f'<p style="margin:0 0 14px;font-size:15px;line-height:1.55">{text_html}</p>'


def facts(rows: list[tuple[str, str]]) -> str:
    cells = "".join(f'<tr><td style="padding:7px 0;color:{MUTED};font-size:13px;width:38%;vertical-align:top">{_e(k)}</td>'
                    f'<td style="padding:7px 0;font-size:14px;font-weight:600">{_e(v)}</td></tr>' for k, v in rows)
    return (f'<table role="presentation" class="stack" width="100%" cellpadding="0" cellspacing="0" '
            f'style="border-top:1px solid #e5e7eb;border-bottom:1px solid #e5e7eb;margin:0 0 18px">{cells}</table>')


def lines_table(rows: list[tuple[str, str]], total: tuple[str, str] | None = None) -> str:
    body = "".join(f'<tr><td style="padding:6px 0;font-size:14px">{_e(a)}</td>'
                   f'<td align="right" style="padding:6px 0;font-size:14px;white-space:nowrap">{_e(b)}</td></tr>' for a, b in rows)
    if total:
        body += (f'<tr><td style="padding:10px 0 0;border-top:2px solid {INK};font-size:16px;font-weight:700">{_e(total[0])}</td>'
                 f'<td align="right" style="padding:10px 0 0;border-top:2px solid {INK};font-size:16px;font-weight:700">{_e(total[1])}</td></tr>')
    return f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 18px">{body}</table>'


def button(url: str, label: str) -> str:
    return (f'<table role="presentation" cellpadding="0" cellspacing="0" style="margin:6px 0 18px"><tr>'
            f'<td style="background:{BRAND};border-radius:8px"><a href="{_e(url)}" style="display:inline-block;padding:12px 22px;'
            f'color:#ffffff;text-decoration:none;font-weight:600;font-size:15px">{_e(label)}</a></td></tr></table>')


def code_box(code: str) -> str:
    return (f'<div style="margin:6px 0 18px;padding:16px;background:#f3f4f6;border-radius:10px;text-align:center;'
            f'font-size:30px;font-weight:700;letter-spacing:8px;font-family:Consolas,monospace">{_e(code)}</div>')


def note(text_html: str) -> str:
    return f'<p style="margin:0 0 14px;font-size:13px;line-height:1.5;color:{MUTED}">{text_html}</p>'


def qr_png(data: str) -> bytes:
    import segno
    buffer = io.BytesIO()
    segno.make(data, error="m").save(buffer, kind="png", scale=6, border=2)
    return buffer.getvalue()


# ---------------------------------------------------------------- bookings
def _seat_label(seat) -> str:
    kind = seat["seat_type"]
    return f"{seat['row_label']}{seat['seat_number']}" + (" (Recliner)" if kind == "RECLINER" else
                                                          " (Premium)" if kind == "PREMIUM" else "")


def _booking_facts(b) -> list[tuple[str, str]]:
    film = b["movie_title"] + (f" ({b.get('movie_language')}, {b.get('duration_minutes')} min)"
                               if b.get("movie_language") else "")
    venue = f"{b['cinema_name']} ({b['cinema_area']})"
    rows = [("Booking ID", b["booking_ref"]), ("Movie", film), ("Theatre", venue)]
    if b.get("cinema_address"):
        rows.append(("Address", b["cinema_address"]))
    rows += [("Screen", b["screen_name"] + (f" · {b['screen_format']}" if b.get("screen_format") else "")),
             ("Date & time", _when(b["start_time"])),
             ("Seats", ", ".join(_seat_label(s) for s in b["seats"]) or "-")]
    return rows


def _amounts(b):
    food = b.get("food_items") or []
    food_total = sum((Decimal(i["unit_price"]) * i["quantity"] for i in food), start=Decimal("0"))
    total = Decimal(b["total_amount"])
    return food, food_total, total - food_total, total


def booking_confirmed(b) -> tuple:
    food, food_total, tickets, total = _amounts(b)
    seats = b["seats"]
    seat_text = ", ".join(_seat_label(s) for s in seats)
    payment = {"SUCCESS": "Paid", None: "Paid"}.get(b.get("payment_status"), b.get("payment_status") or "Paid")
    ticket_rows = [(f"Seat {_seat_label(s)}", _money(s["price"])) for s in seats]
    food_rows = [(f"{i['quantity']} x {i['name']} @ {_money(i['unit_price'])}",
                  _money(Decimal(i["unit_price"]) * i["quantity"])) for i in food]
    html = p(f"Hello {_e(b['full_name'])}, your tickets are confirmed. Show the QR code or your booking ID at the cinema.")
    html += facts(_booking_facts(b) + [("Payment", f"{payment} · ref {b.get('payment_ref') or '-'}")])
    html += f'<h2 style="margin:4px 0 8px;font-size:16px">Tickets</h2>' + lines_table(ticket_rows, ("Ticket subtotal", _money(tickets)))
    if food:
        html += (f'<h2 style="margin:4px 0 8px;font-size:16px">Food &amp; beverages</h2>'
                 + note("Collect at the food counter with your booking ID.")
                 + lines_table(food_rows, ("Food subtotal", _money(food_total))))
    html += lines_table([("Ticket subtotal", _money(tickets)), ("Food subtotal", _money(food_total))],
                        ("Grand total paid", _money(total)))
    html += ('<div style="text-align:center;margin:8px 0 18px"><img src="cid:booking-qr" width="180" height="180" '
             f'alt="QR code for booking {_e(b["booking_ref"])}" style="display:inline-block;border:0"><br>'
             f'<span style="font-size:13px;color:{MUTED}">Booking {_e(b["booking_ref"])}</span></div>')
    html += button(_site(f"/booking/{b['booking_ref']}"), "View your booking")
    html += note("Cancellations are possible up to the cut-off shown on your booking page. Enjoy the movie!")

    text = [f"Hello {b['full_name']},", "", "Your tickets are confirmed.", "",
            f"Booking: {b['booking_ref']}", f"Movie: {b['movie_title']}",
            f"Theatre: {b['cinema_name']} ({b['cinema_area']})", f"Screen: {b['screen_name']}",
            f"Show: {_when(b['start_time'])}", f"Seats: {seat_text}", ""]
    for label, amount in ticket_rows:
        text.append(f"  {label}: {amount}")
    if food:
        text.append("Food & beverages (collect at the counter with your booking reference):")
        for i in food:
            price = Decimal(i["unit_price"])
            text.append(f"  {i['quantity']} x {i['name']} @ INR {price:.2f} = INR {price * i['quantity']:.2f}")
        text.append("")
    text += [f"Tickets: INR {tickets:.2f}", f"Food & beverages: INR {food_total:.2f}",
             f"Grand total paid: INR {total:.2f}", f"Payment status: {payment}",
             f"Payment reference: {b.get('payment_ref') or '-'}", "",
             f"Your booking: {_site('/booking/' + b['booking_ref'])}",
             "Show your booking reference at the cinema. Enjoy the movie!", "CineBook"]
    qr = qr_png(f"CINEBOOK:{b['booking_ref']}")
    attachments = [{"cid": "booking-qr", "mime": "image/png", "filename": f"{b['booking_ref']}.png",
                    "base64": base64.b64encode(qr).decode()}]
    return (f"Your CineBook booking {b['booking_ref']} is confirmed", layout("Your tickets are confirmed",
            f"{b['movie_title']} · {_when(b['start_time'])} · {seat_text}", html), "\n".join(text), attachments)


def payment_receipt(b) -> tuple:
    food, food_total, tickets, total = _amounts(b)
    rows = [(f"{len(b['seats'])} ticket(s) · {b['movie_title']}", _money(tickets))]
    rows += [(f"{i['quantity']} x {i['name']}", _money(Decimal(i["unit_price"]) * i["quantity"])) for i in food]
    when = b.get("confirmed_at") or b.get("created_at")
    html = p(f"Hello {_e(b['full_name'])}, we received your payment. This is your receipt.")
    html += facts([("Receipt for booking", b["booking_ref"]), ("Payment reference", b.get("payment_ref") or "-"),
                   ("Paid on", _when(when) if when else "-"), ("Status", "Paid")])
    html += lines_table(rows + [("Ticket subtotal", _money(tickets)), ("Food subtotal", _money(food_total))],
                        ("Total paid", _money(total)))
    html += note("Prices include applicable taxes. Keep this email for your records.")
    text = [f"Hello {b['full_name']},", "", "We received your payment. This is your receipt.", "",
            f"Booking: {b['booking_ref']}", f"Payment reference: {b.get('payment_ref') or '-'}",
            f"Paid on: {_when(when) if when else '-'}", ""]
    text += [f"  {a}: {m}" for a, m in rows]
    text += ["", f"Ticket subtotal: INR {tickets:.2f}", f"Food subtotal: INR {food_total:.2f}",
             f"Total paid: INR {total:.2f}", "", "CineBook"]
    return (f"Payment receipt for CineBook booking {b['booking_ref']}", layout("Payment received", f"Total paid {_money(total)}", html),
            "\n".join(text), [])


def booking_cancelled(b, reason: str | None = None) -> tuple:
    if b.get("refund_ref"):
        refund = (f"A refund of INR {Decimal(b['total_amount']):.2f} has been started to your original payment method "
                  f"(refund reference {b['refund_ref']}). Banks usually take 5-7 working days to show it.")
    else:
        refund = "No payment was taken for this booking."
    html = p(f"Hello {_e(b['full_name'])}, booking <strong>{_e(b['booking_ref'])}</strong> has been cancelled.")
    if reason:
        html += p(f"Reason: {_e(reason)}")
    html += facts(_booking_facts(b)) + p(_e(refund))
    text = (f"Hello {b['full_name']},\n\nBooking {b['booking_ref']} for {b['movie_title']} at "
            f"{b['cinema_name']} ({b['cinema_area']}) has been cancelled.\n"
            + (f"Reason: {reason}\n" if reason else "") + f"\n{refund}\n\nCineBook")
    return (f"Your CineBook booking {b['booking_ref']} is cancelled", layout("Booking cancelled", refund, html), text, [])


def show_changed(b, reason: str | None = None) -> tuple:
    """The cinema cancelled (or moved) the show: the booking is cancelled and refunded in full."""
    subject, _, _, _ = booking_cancelled(b, reason)
    refund = (f"You will receive a full refund of INR {Decimal(b['total_amount']):.2f} (reference {b['refund_ref']})."
              if b.get("refund_ref") else "No payment was taken for this booking.")
    html = p(f"Hello {_e(b['full_name'])}, we are sorry: the cinema had to cancel the show you booked. "
             f"Your booking <strong>{_e(b['booking_ref'])}</strong> is cancelled.")
    if reason:
        html += p(f"Reason given by the cinema: {_e(reason)}")
    html += facts(_booking_facts(b)) + p(_e(refund)) + button(_site("/"), "Find another show")
    text = (f"Hello {b['full_name']},\n\nThe cinema had to cancel the show you booked, so booking {b['booking_ref']} "
            f"for {b['movie_title']} at {b['cinema_name']} ({b['cinema_area']}) on {_when(b['start_time'])} is cancelled.\n"
            + (f"Reason: {reason}\n" if reason else "") + f"\n{refund}\n\nFind another show: {_site('/')}\n\nCineBook")
    return (f"Show cancelled: your CineBook booking {b['booking_ref']}", layout("Your show was cancelled", refund, html),
            text, [])


def refund_status(b, status: str, amount, refund_ref: str) -> tuple:
    if status == "INITIATED":
        title, message = "Refund on its way", (f"Your refund of {_money(amount)} has been sent to your original payment "
                                               f"method. Banks usually take 5-7 working days to show it.")
    else:
        title, message = "We are working on your refund", ("We could not complete your refund automatically. Our team has "
                                                           "been alerted and will contact you; no action is needed.")
    html = p(f"Hello {_e(b['full_name'])},") + p(_e(message))
    html += facts([("Booking ID", b["booking_ref"]), ("Refund reference", refund_ref), ("Amount", _money(amount)),
                   ("Status", "Sent to your bank" if status == "INITIATED" else "Needs attention")])
    text = (f"Hello {b['full_name']},\n\n{message}\n\nBooking: {b['booking_ref']}\nRefund reference: {refund_ref}\n"
            f"Amount: {_money(amount)}\n\nCineBook")
    return (f"Refund update for CineBook booking {b['booking_ref']}", layout(title, message, html), text, [])


def show_reminder(b) -> tuple:
    seats = ", ".join(_seat_label(s) for s in b["seats"])
    html = p(f"Hello {_e(b['full_name'])}, your show starts soon.") + facts(_booking_facts(b))
    if b.get("food_items"):
        html += p("Your food &amp; beverage order is ready to collect at the counter with your booking ID.")
    html += button(_site(f"/booking/{b['booking_ref']}"), "Open your ticket")
    html += note("Please arrive 15 minutes early. A-certificate films need photo ID.")
    text = (f"Hello {b['full_name']},\n\nReminder: {b['movie_title']} at {b['cinema_name']} ({b['cinema_area']}), "
            f"{b['screen_name']}, {_when(b['start_time'])}.\nSeats: {seats}\nBooking: {b['booking_ref']}\n\n"
            f"Your ticket: {_site('/booking/' + b['booking_ref'])}\n\nCineBook")
    return (f"Reminder: {b['movie_title']} at {_when(b['start_time'])}",
            layout("Your movie starts soon", f"{b['movie_title']} · {_when(b['start_time'])}", html), text, [])


# ---------------------------------------------------------------- accounts
def welcome(name: str) -> tuple:
    html = p(f"Hello {_e(name)}, welcome to CineBook!") + p("Pick a city, a theatre and a show, choose your seats "
                                                            "and add popcorn before you arrive.")
    html += button(_site("/"), "Browse movies")
    text = f"Hello {name},\n\nWelcome to CineBook! Browse movies: {_site('/')}\n\nCineBook"
    return "Welcome to CineBook", layout("Welcome to CineBook", "Your account is ready", html), text, []


def verify_email(name: str, code: str, minutes: int) -> tuple:
    html = p(f"Hello {_e(name)}, enter this code to verify your email address:") + code_box(code)
    html += note(f"The code expires in {minutes} minutes. If you did not create a CineBook account, ignore this email.")
    text = (f"Hello {name},\n\nYour CineBook verification code is {code}\nIt expires in {minutes} minutes.\n\n"
            "If you did not create a CineBook account, ignore this email.\n\nCineBook")
    return f"{code} is your CineBook verification code", layout("Verify your email", f"Your code is {code}", html), text, []


def password_reset(name: str, code: str, minutes: int) -> tuple:
    html = p(f"Hello {_e(name)}, use this code to reset your CineBook password:") + code_box(code)
    html += note(f"The code expires in {minutes} minutes and works once. If you did not ask for a reset, ignore this "
                 "email: your password stays the same.")
    text = (f"Hello {name},\n\nYour CineBook password reset code is {code}\nIt expires in {minutes} minutes.\n\n"
            "If you did not ask for a reset, ignore this email.\n\nCineBook")
    return "Reset your CineBook password", layout("Reset your password", f"Your code is {code}", html), text, []


# ---------------------------------------------------------------- operations
def admin_alert(subject: str, message: str, details: dict | None = None) -> tuple:
    rows = [(str(k), str(v)) for k, v in (details or {}).items()]
    html = p(_e(message)) + (facts(rows) if rows else "") + button(_site("/admin"), "Open the admin console")
    text = message + ("\n\n" + "\n".join(f"{k}: {v}" for k, v in rows) if rows else "") + f"\n\n{_site('/admin')}"
    return f"[CineBook alert] {subject}", layout(subject, message, html), text, []


def test_email(provider: str) -> tuple:
    html = p("This is a test email from the CineBook admin console.") + facts([("Provider", provider)])
    html += note("If you can read this, CineBook can send email.")
    return ("CineBook test email", layout("Email is working", "Test email from CineBook", html),
            f"This is a test email from the CineBook admin console.\nProvider: {provider}\n\nCineBook", [])
