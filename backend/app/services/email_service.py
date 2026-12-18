from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
import html
import logging
import re
import smtplib
from typing import Any, Literal

from pymongo.database import Database

from ..config.settings import get_settings
from ..models.bill_model import MONTHLY_BILLS_COLLECTION
from ..models.shop_model import SHOPS_COLLECTION, serialize_shop
from ..utils.date_helpers import utc_now
from .exceptions import ValidationError
from .invoice_pdf_service import generate_gst_tax_invoice_pdf, get_next_invoice_number
from .shop_service import _build_id_candidates

_MONTH_ABBR = [
    "JAN",
    "FEB",
    "MAR",
    "APR",
    "MAY",
    "JUN",
    "JUL",
    "AUG",
    "SEP",
    "OCT",
    "NOV",
    "DEC",
]

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def format_statement_month_label(billing_month: str) -> str:
    """Convert '2026-11' -> \"NOV'26\"."""
    match = re.fullmatch(r"(\d{4})-(\d{2})", (billing_month or "").strip())
    if not match:
        return (billing_month or "").strip().upper()
    year_short = match.group(1)[-2:]
    month_idx = int(match.group(2)) - 1
    if 0 <= month_idx < 12:
        return f"{_MONTH_ABBR[month_idx]}'{year_short}"
    return (billing_month or "").strip().upper()


def _fmt_amount(value: Any) -> str:
    num = float(value or 0.0)
    if num.is_integer():
        return f"{int(num):,}"
    return f"{num:,.2f}"


def build_monthly_statement_html(
    shop_name: str,
    billing_month: str,
    bill: dict[str, Any],
) -> str:
    """Render the 2-column bordered HTML monthly billing statement matching the exact layout."""
    month_label = html.escape(format_statement_month_label(billing_month))
    safe_shop = html.escape(shop_name)

    gst_lic_fee = float(bill.get("gst_licensing_fee", 0.0) or 0.0)
    gst_18 = round(gst_lic_fee * 0.18, 2)
    mg_lic_fee = float(bill.get("rs_licensing_fee", 0.0) or 0.0)
    maintenance = float(bill.get("maintenance", 0.0) or 0.0)
    eb_charges = float(bill.get("eb_charges", 0.0) or 0.0)
    monthly_total = float(bill.get("monthly_total", 0.0) or 0.0)
    outstanding = float(bill.get("previous_outstandings", 0.0) or 0.0)
    total_balance = float(
        bill.get("total_balance", round(monthly_total + outstanding, 2)) or 0.0
    )

    outstanding_cell = _fmt_amount(outstanding) if outstanding > 0 else ""

    rows = [
        ("GST Licensing Fee", _fmt_amount(gst_lic_fee), "#000000"),
        ("GST(18%)", _fmt_amount(gst_18), "#000000"),
        ("MG &amp; Licensing Fee", _fmt_amount(mg_lic_fee), "#000000"),
        ("Maintenance", _fmt_amount(maintenance), "#000000"),
        ("EB Charges", _fmt_amount(eb_charges), "#000000"),
        ("Monthly Total", _fmt_amount(monthly_total), "#000000"),
        ("Outstanding", outstanding_cell, "#DC2626"),
    ]

    body_rows_html = "\n".join(
        f"""
        <tr style="background-color:#FFFFFF;">
          <td style="border:1px solid #334155;padding:9px 14px;font-weight:700;color:{label_color};text-align:left;">{label}</td>
          <td style="border:1px solid #334155;padding:9px 14px;font-weight:600;color:#000000;text-align:right;">{val}</td>
        </tr>"""
        for label, val, label_color in rows
    )

    return f"""<!DOCTYPE html>
<html>
<body style="margin:0;padding:16px;font-family:Arial,Helvetica,sans-serif;background-color:#f8fafc;color:#000000;">
  <table role="presentation" cellpadding="0" cellspacing="0" style="width:100%;max-width:440px;border-collapse:collapse;background-color:#FFFFFF;border:1px solid #334155;">
    <thead>
      <tr style="background-color:#B7D59C;">
        <th style="border:1px solid #334155;padding:10px 14px;font-weight:700;color:#000000;text-align:left;">{month_label}</th>
        <th style="border:1px solid #334155;padding:10px 14px;font-weight:700;color:#000000;text-align:right;">{safe_shop}</th>
      </tr>
    </thead>
    <tbody>
{body_rows_html}
    </tbody>
    <tfoot>
      <tr style="background-color:#FDE68A;">
        <td style="border:1px solid #334155;padding:10px 14px;font-weight:700;color:#000000;text-align:left;">TOTAL</td>
        <td style="border:1px solid #334155;padding:10px 14px;font-weight:700;color:#000000;text-align:right;">{_fmt_amount(total_balance)}</td>
      </tr>
    </tfoot>
  </table>
</body>
</html>"""


def build_monthly_statement_text(
    shop_name: str,
    billing_month: str,
    bill: dict[str, Any],
) -> str:
    """Plain-text fallback for the monthly billing statement."""
    month_label = format_statement_month_label(billing_month)
    gst_lic_fee = float(bill.get("gst_licensing_fee", 0.0) or 0.0)
    gst_18 = round(gst_lic_fee * 0.18, 2)
    mg_lic_fee = float(bill.get("rs_licensing_fee", 0.0) or 0.0)
    maintenance = float(bill.get("maintenance", 0.0) or 0.0)
    eb_charges = float(bill.get("eb_charges", 0.0) or 0.0)
    monthly_total = float(bill.get("monthly_total", 0.0) or 0.0)
    outstanding = float(bill.get("previous_outstandings", 0.0) or 0.0)
    total_balance = float(
        bill.get("total_balance", round(monthly_total + outstanding, 2)) or 0.0
    )

    lines = [
        f"{month_label} | {shop_name}",
        f"GST Licensing Fee: {_fmt_amount(gst_lic_fee)}",
        f"GST(18%): {_fmt_amount(gst_18)}",
        f"MG & Licensing Fee: {_fmt_amount(mg_lic_fee)}",
        f"Maintenance: {_fmt_amount(maintenance)}",
        f"EB Charges: {_fmt_amount(eb_charges)}",
        f"Monthly Total: {_fmt_amount(monthly_total)}",
        f"Outstanding: {_fmt_amount(outstanding) if outstanding > 0 else ''}",
        f"TOTAL: {_fmt_amount(total_balance)}",
    ]
    return "\n".join(lines)


def send_monthly_bill_emails(
    db: Database,
    *,
    billing_month: str,
    shop_ids: list[str],
    template_type: Literal["gst", "invoice"] = "gst",
) -> dict[str, Any]:
    """Send GST Tax Invoice PDF or HTML Monthly Statement emails to selected active shops via SMTP."""
    settings = get_settings()
    app_password = "".join((settings.SMTP_APP_PASSWORD or "").split())
    if not app_password:
        raise ValidationError(
            "SMTP_APP_PASSWORD is not configured. Please add "
            "SMTP_APP_PASSWORD=<16-char Gmail App Password> for "
            f"{settings.SMTP_SENDER_EMAIL} in backend/.env."
        )

    unique_ids = list(dict.fromkeys(sid.strip() for sid in shop_ids if sid and sid.strip()))
    if not unique_ids:
        raise ValidationError("At least one shop_id must be selected.")

    id_candidates = _build_id_candidates(unique_ids)
    shops = [
        serialize_shop(doc)
        for doc in db[SHOPS_COLLECTION].find({"_id": {"$in": id_candidates}})
    ]
    shops_by_id = {s["id"]: s for s in shops}

    sent_to: list[str] = []
    skipped_shops: list[str] = []
    failed_shops: list[str] = []
    month_label = format_statement_month_label(billing_month)
    now = utc_now()

    valid_targets: list[tuple[dict[str, Any], dict[str, Any], str]] = []
    for sid in unique_ids:
        shop = shops_by_id.get(sid)
        if shop is None:
            skipped_shops.append(f"{sid} (not found in Shops Master)")
            continue
        email = (shop.get("email_id") or "").strip()
        if not email or not _EMAIL_RE.fullmatch(email):
            skipped_shops.append(f"{shop['shop_name']} (missing valid email)")
            continue
        bill = db[MONTHLY_BILLS_COLLECTION].find_one(
            {"shop_id": sid, "billing_month": billing_month}
        )
        if bill is None:
            skipped_shops.append(f"{shop['shop_name']} (no bill for {billing_month})")
            continue
        valid_targets.append((shop, bill, email))

    if not valid_targets:
        return {
            "template_type": template_type,
            "sent_count": 0,
            "sent_to": sent_to,
            "skipped_shops": skipped_shops,
            "failed_shops": failed_shops,
        }

    with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=20) as server:
        server.ehlo()
        server.starttls()
        server.ehlo()
        server.login(settings.SMTP_SENDER_EMAIL, app_password)

        for idx, (shop, bill, recipient_email) in enumerate(valid_targets, start=101):
            extra_bill_updates: dict[str, Any] = {}
            try:
                if template_type == "invoice":
                    invoice_no = get_next_invoice_number(db)
                    extra_bill_updates = {
                        "last_invoice_no": invoice_no,
                        "last_invoice_date": now.date().isoformat(),
                    }
                    pdf_bytes, pdf_filename = generate_gst_tax_invoice_pdf(
                        shop, bill, billing_month, invoice_no=invoice_no
                    )
                    msg = MIMEMultipart("mixed")
                    msg["Subject"] = (
                        f"Tax Invoice #{invoice_no} - {shop['shop_name']} ({month_label})"
                    )
                    msg["From"] = settings.SMTP_SENDER_EMAIL
                    msg["To"] = recipient_email

                    cover_html = (
                        f"<p>Dear {html.escape(shop['shop_name'])},</p>"
                        f"<p>Please find attached the <strong>GST Tax Invoice (#{invoice_no})</strong> "
                        f"for <strong>{html.escape(month_label)}</strong> from <strong>CHENNAI FOOD TOWN</strong>.</p>"
                        "<p>Regards,<br/>Chennai Food Town</p>"
                    )
                    msg.attach(MIMEText(cover_html, "html", "utf-8"))
                    pdf_part = MIMEApplication(pdf_bytes, _subtype="pdf")
                    pdf_part.add_header(
                        "Content-Disposition", "attachment", filename=pdf_filename
                    )
                    msg.attach(pdf_part)
                else:
                    msg = MIMEMultipart("alternative")
                    msg["Subject"] = (
                        f"Monthly Billing Statement - {shop['shop_name']} ({month_label})"
                    )
                    msg["From"] = settings.SMTP_SENDER_EMAIL
                    msg["To"] = recipient_email

                    text_part = MIMEText(
                        build_monthly_statement_text(shop["shop_name"], billing_month, bill),
                        "plain",
                        "utf-8",
                    )
                    html_part = MIMEText(
                        build_monthly_statement_html(shop["shop_name"], billing_month, bill),
                        "html",
                        "utf-8",
                    )
                    msg.attach(text_part)
                    msg.attach(html_part)

                server.sendmail(
                    settings.SMTP_SENDER_EMAIL,
                    [recipient_email],
                    msg.as_string(),
                )
                db[MONTHLY_BILLS_COLLECTION].update_one(
                    {"_id": bill["_id"]},
                    {"$set": {"last_emailed_at": now, **extra_bill_updates}},
                )
                sent_to.append(f"{shop['shop_name']} <{recipient_email}>")
            except Exception as exc:
                failed_shops.append(f"{shop['shop_name']} <{recipient_email}>: {exc}")

    return {
        "template_type": template_type,
        "sent_count": len(sent_to),
        "sent_to": sent_to,
        "skipped_shops": skipped_shops,
        "failed_shops": failed_shops,
    }


_logger = logging.getLogger(__name__)


def send_advance_threshold_alert_email(
    db: Database,
    shop: dict[str, Any],
    bill: dict[str, Any],
    threshold_info: dict[str, Any],
    force_manual: bool = False,
) -> bool:
    """
    Automatically email the shop owner when pending balance exceeds 50% of Security Advance.
    Guarded by bill['advance_50_alert_sent'] so it sends at most once per (shop, billing_month),
    unless force_manual=True.
    """
    if not force_manual and not threshold_info.get("exceeds_50_percent_advance"):
        return False
    if not force_manual and bill.get("advance_50_alert_sent"):
        return False

    recipient_email = (shop.get("email_id") or "").strip()
    if not recipient_email or not _EMAIL_RE.fullmatch(recipient_email):
        return False

    settings = get_settings()
    app_password = "".join((settings.SMTP_APP_PASSWORD or "").split())
    if not app_password:
        _logger.warning("Skipping >50%% advance alert email: SMTP_APP_PASSWORD not configured.")
        return False

    shop_name = str(shop.get("shop_name") or bill.get("shop_name") or "Shop")
    billing_month = str(bill.get("billing_month") or "")
    advance_amt = float(threshold_info.get("advance_amount", 0.0))
    threshold_amt = float(threshold_info.get("advance_50_threshold", 0.0))
    pending_amt = float(
        bill.get("total_balance") or bill.get("pending_amount") or bill.get("balance_due") or 0.0
    )

    subject = (
        f"[Chennai Food Town] Payment Alert: Pending Balance Exceeds 50% "
        f"of Security Advance ({billing_month})"
    )

    text_body = (
        f"Dear {shop_name},\n\n"
        f"This is a formal payment reminder from Chennai Food Town.\n\n"
        f"Your current pending balance for {billing_month} has exceeded 50% of your Security Advance:\n"
        f"- Shop Name: {shop_name}\n"
        f"- Billing Month: {billing_month}\n"
        f"- Security Advance: Rs. {_fmt_amount(advance_amt)}\n"
        f"- 50% Advance Threshold: Rs. {_fmt_amount(threshold_amt)}\n"
        f"- Current Pending Balance: Rs. {_fmt_amount(pending_amt)}\n\n"
        f"Kindly arrange prompt settlement of the pending dues.\n\n"
        f"Regards,\nChennai Food Town Management"
    )

    safe_shop = html.escape(shop_name)
    safe_month = html.escape(billing_month)
    html_body = f"""<!DOCTYPE html>
<html>
<body style="margin:0;padding:18px;font-family:Arial,Helvetica,sans-serif;background-color:#f8fafc;color:#0f172a;">
  <div style="max-width:520px;background:#ffffff;border:1px solid #e2e8f0;border-top:4px solid #dc2626;border-radius:8px;padding:20px;">
    <h2 style="margin:0 0 12px 0;font-size:17px;color:#b91c1c;">Payment Alert: Pending Balance Exceeds 50% of Security Advance</h2>
    <p style="margin:0 0 14px 0;font-size:13.5px;line-height:1.5;color:#334155;">
      Dear <strong>{safe_shop}</strong>,<br/>
      Your pending balance for <strong>{safe_month}</strong> has exceeded 50% of your Security Advance. Please review the summary below and arrange prompt settlement.
    </p>
    <table role="presentation" cellpadding="0" cellspacing="0" style="width:100%;border-collapse:collapse;font-size:13px;margin-bottom:16px;">
      <tr>
        <td style="border:1px solid #cbd5e1;padding:8px 12px;font-weight:700;background:#f8fafc;">Shop Name</td>
        <td style="border:1px solid #cbd5e1;padding:8px 12px;text-align:right;">{safe_shop}</td>
      </tr>
      <tr>
        <td style="border:1px solid #cbd5e1;padding:8px 12px;font-weight:700;background:#f8fafc;">Billing Month</td>
        <td style="border:1px solid #cbd5e1;padding:8px 12px;text-align:right;">{safe_month}</td>
      </tr>
      <tr>
        <td style="border:1px solid #cbd5e1;padding:8px 12px;font-weight:700;background:#f8fafc;">Security Advance (₹)</td>
        <td style="border:1px solid #cbd5e1;padding:8px 12px;text-align:right;">₹{_fmt_amount(advance_amt)}</td>
      </tr>
      <tr>
        <td style="border:1px solid #cbd5e1;padding:8px 12px;font-weight:700;background:#f8fafc;">50% Advance Threshold (₹)</td>
        <td style="border:1px solid #cbd5e1;padding:8px 12px;text-align:right;">₹{_fmt_amount(threshold_amt)}</td>
      </tr>
      <tr style="background:#fef2f2;">
        <td style="border:1px solid #cbd5e1;padding:9px 12px;font-weight:700;color:#b91c1c;">Current Pending Balance (₹)</td>
        <td style="border:1px solid #cbd5e1;padding:9px 12px;text-align:right;font-weight:700;color:#b91c1c;">₹{_fmt_amount(pending_amt)}</td>
      </tr>
    </table>
    <p style="margin:0;font-size:12.5px;color:#475569;">Regards,<br/><strong>Chennai Food Town Management</strong></p>
  </div>
</body>
</html>"""

    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = settings.SMTP_SENDER_EMAIL
    msg["To"] = recipient_email
    msg.attach(MIMEText(text_body, "plain", "utf-8"))
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    try:
        with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=20) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(settings.SMTP_SENDER_EMAIL, app_password)
            server.sendmail(settings.SMTP_SENDER_EMAIL, [recipient_email], msg.as_string())

        bill_oid = bill.get("_id")
        sent_at = utc_now().isoformat()
        if bill_oid is not None:
            db[MONTHLY_BILLS_COLLECTION].update_one(
                {"_id": bill_oid},
                {"$set": {"advance_50_alert_sent": True, "advance_50_alert_sent_at": sent_at}},
            )
        elif bill.get("shop_id") and billing_month:
            db[MONTHLY_BILLS_COLLECTION].update_one(
                {"shop_id": bill["shop_id"], "billing_month": billing_month},
                {"$set": {"advance_50_alert_sent": True, "advance_50_alert_sent_at": sent_at}},
            )
        return True
    except Exception as exc:
        _logger.error("Failed to send >50%% advance alert email to %s: %s", recipient_email, exc)
        return False
