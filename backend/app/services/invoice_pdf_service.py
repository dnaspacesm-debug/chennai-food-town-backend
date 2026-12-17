import calendar
from datetime import date, datetime, timedelta
from io import BytesIO
from pathlib import Path
import re
from typing import Any
from zoneinfo import ZoneInfo

from pymongo import ReturnDocument
from pymongo.database import Database
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas

SIGNATURE_PATH = Path(__file__).resolve().parents[1] / "assets" / "authorised_signature.png"
LOGO_PATH = Path(__file__).resolve().parents[1] / "assets" / "cft_logo.png"

_ONES = [
    "",
    "ONE",
    "TWO",
    "THREE",
    "FOUR",
    "FIVE",
    "SIX",
    "SEVEN",
    "EIGHT",
    "NINE",
    "TEN",
    "ELEVEN",
    "TWELVE",
    "THIRTEEN",
    "FOURTEEN",
    "FIFTEEN",
    "SIXTEEN",
    "SEVENTEEN",
    "EIGHTEEN",
    "NINETEEN",
]
_TENS = [
    "",
    "",
    "TWENTY",
    "THIRTY",
    "FORTY",
    "FIFTY",
    "SIXTY",
    "SEVENTY",
    "EIGHTY",
    "NINETY",
]
_MONTH_SHORT = [
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
]


def _two_digit_words(n: int) -> str:
    if n < 20:
        return _ONES[n]
    return f"{_TENS[n // 10]} {_ONES[n % 10]}".strip()


def _three_digit_words(n: int) -> str:
    if n < 100:
        return _two_digit_words(n)
    rem = n % 100
    head = f"{_ONES[n // 100]} HUNDRED"
    return f"{head} {_two_digit_words(rem)}".strip() if rem else head


def amount_to_indian_words(amount: float) -> str:
    """Convert numeric rupee amount to Indian numbering words (e.g. ELEVEN THOUSAND EIGHT HUNDRED RUPEES ONLY)."""
    val = round(float(amount or 0.0), 2)
    rupees = int(val)
    paise = round((val - rupees) * 100)

    if rupees == 0:
        words = "ZERO"
    else:
        parts: list[str] = []
        crore = rupees // 10000000
        rupees %= 10000000
        lakh = rupees // 100000
        rupees %= 100000
        thousand = rupees // 1000
        rupees %= 1000
        if crore:
            parts.append(f"{_two_digit_words(crore)} CRORE")
        if lakh:
            parts.append(f"{_two_digit_words(lakh)} LAKH")
        if thousand:
            parts.append(f"{_two_digit_words(thousand)} THOUSAND")
        if rupees:
            parts.append(_three_digit_words(rupees))
        words = " ".join(parts).strip()

    if paise > 0:
        return f"{words} RUPEES AND {_two_digit_words(paise)} PAISE ONLY"
    return f"{words} RUPEES ONLY"


def _fmt_money(val: float) -> str:
    return f"{float(val or 0.0):,.2f}"


def _format_for_month(billing_month: str) -> str:
    match = re.fullmatch(r"(\d{4})-(\d{2})", (billing_month or "").strip())
    if not match:
        return billing_month
    yr = match.group(1)[-2:]
    idx = int(match.group(2)) - 1
    if 0 <= idx < 12:
        return f"For {_MONTH_SHORT[idx]} {yr}"
    return billing_month


def _compute_invoice_and_due_dates(billing_month: str) -> tuple[date, date]:
    """Return (current_daily_IST_date, current_date + 17 days)."""
    _ = billing_month
    try:
        inv_date = datetime.now(ZoneInfo("Asia/Kolkata")).date()
    except Exception:
        inv_date = date.today()
    due_date = inv_date + timedelta(days=17)
    return inv_date, due_date


def _slugify(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "-", (name or "Shop").strip()).strip("-")
    return cleaned or "Shop"


def get_next_invoice_number(db: Database, base_seq: int = -1) -> int:
    """Atomically increment and return the sequential invoice number starting from 0 (0, 1, 2, ...)."""
    counters = db["counters"]
    counter_id = "tax_invoice_number"
    if hasattr(counters, "find_one_and_update"):
        if counters.find_one({"_id": counter_id}) is None:
            counters.update_one(
                {"_id": counter_id},
                {"$setOnInsert": {"seq": base_seq}},
                upsert=True,
            )
        updated = counters.find_one_and_update(
            {"_id": counter_id},
            {"$inc": {"seq": 1}},
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        return int(updated["seq"])

    existing = counters.find_one({"_id": counter_id})
    if existing is None:
        next_seq = base_seq + 1
        counters.insert_one({"_id": counter_id, "seq": next_seq})
        return next_seq
    next_seq = int(existing.get("seq", base_seq)) + 1
    counters.update_one({"_id": counter_id}, {"$set": {"seq": next_seq}})
    return next_seq


def reset_invoice_counter(db: Database, start_before: int = -1) -> int:
    """Reset the invoice counter so the next generated invoice number is 0."""
    counters = db["counters"]
    counter_id = "tax_invoice_number"
    counters.update_one(
        {"_id": counter_id},
        {"$set": {"seq": start_before}},
        upsert=True,
    )
    return start_before + 1


def _draw_cft_circular_logo(c: canvas.Canvas, cx: float, cy: float, radius: float) -> None:
    """Draw the double-ring solid red (#E31E24) CHENNAI FOOD TOWN circular badge."""
    logo_red = colors.HexColor("#E31E24")
    c.saveState()
    c.setFillColor(logo_red)
    c.setStrokeColor(logo_red)
    c.circle(cx, cy, radius, stroke=0, fill=1)

    c.setStrokeColor(colors.white)
    c.setLineWidth(1.8)
    c.circle(cx, cy, radius - 3.2, stroke=1, fill=0)

    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 5.8)
    c.drawCentredString(cx, cy + 8.5, "CHENNAI")
    c.setFont("Helvetica-Bold", 10.5)
    c.drawCentredString(cx, cy - 2.0, "FOOD")
    c.setFont("Helvetica-Bold", 7.2)
    c.drawCentredString(cx, cy - 11.0, "TOWN")
    c.restoreState()


def generate_gst_tax_invoice_pdf(
    shop: dict[str, Any],
    bill: dict[str, Any],
    billing_month: str,
    invoice_no: int = 0,
) -> tuple[bytes, str]:
    """
    Generate the CHENNAI FOOD TOWN - TAX INVOICE (ORIGINAL FOR RECIPIENT) PDF
    matching the attached Invoice_107 reference template 1:1.
    """
    buf = BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    width, height = A4
    margin_x = 14 * mm
    content_w = width - 2 * margin_x
    border_red = colors.HexColor("#B91C1C")
    dark_text = colors.HexColor("#111827")

    y = height - 18 * mm

    # --- Top Company Header + Circular Logo ---
    logo_r = 19.5
    if LOGO_PATH.exists():
        logo_size = logo_r * 2
        c.drawImage(
            ImageReader(str(LOGO_PATH)),
            margin_x,
            y - 14 - logo_r,
            width=logo_size,
            height=logo_size,
            preserveAspectRatio=True,
            anchor="c",
            mask="auto",
        )
    else:
        _draw_cft_circular_logo(c, margin_x + logo_r, y - 14, logo_r)

    text_x = margin_x + logo_r * 2 + 12
    c.setFillColor(dark_text)
    c.setFont("Helvetica-Bold", 15)
    c.drawString(text_x, y, "CHENNAI FOOD TOWN")
    c.setFont("Helvetica", 8.5)
    c.drawString(text_x, y - 13, "35/1 200 Feet Radial Road, Thoraipakkam")
    c.drawString(text_x, y - 24, "Thoraipakkam Tollgate")
    c.drawString(text_x, y - 35, "Chennai, Tamil Nadu - 600097")

    right_x = width - margin_x
    c.setFont("Helvetica-Bold", 8.5)
    c.drawRightString(right_x, y, "Name : Ramya Devi Radhakrishnan")
    c.drawRightString(right_x, y - 12, "Phone : 9962212722")
    c.drawRightString(right_x, y - 24, "Email : cft.manage@gmail.com")
    c.drawRightString(right_x, y - 36, "Website : www.chennaifoodtown.com")

    y -= 52

    # --- Red-bordered GSTIN / TAX INVOICE Banner ---
    banner_h = 20
    c.setStrokeColor(border_red)
    c.setLineWidth(1.2)
    c.rect(margin_x, y - banner_h, content_w, banner_h)
    c.setFillColor(dark_text)
    c.setFont("Helvetica-Bold", 9.5)
    c.drawString(margin_x + 6, y - 14, "GSTIN : 33CFLPR8977P1Z5")
    c.setFillColor(border_red)
    c.setFont("Helvetica-Bold", 12)
    c.drawCentredString(width / 2, y - 14, "TAX INVOICE")
    c.setFillColor(dark_text)
    c.setFont("Helvetica-Bold", 8.5)
    c.drawRightString(right_x - 6, y - 14, "ORIGINAL FOR RECIPIENT")

    y -= banner_h

    # --- Customer Detail & Invoice Metadata Grid ---
    cust_h = 108
    mid_x = margin_x + content_w * 0.52
    c.rect(margin_x, y - cust_h, content_w, cust_h)
    c.line(mid_x, y, mid_x, y - cust_h)
    c.line(margin_x, y - 16, mid_x, y - 16)

    c.setFont("Helvetica-Bold", 8.5)
    c.drawCentredString((margin_x + mid_x) / 2, y - 11.5, "Customer Detail")

    shop_name = str(shop.get("shop_name") or "")
    address = str(shop.get("address") or "").strip()
    phone = str(shop.get("contact_number") or "").strip()

    raw_gst = str(shop.get("gst_number") or "").strip()
    if not raw_gst or raw_gst == "-":
        gstin = ""
        pan = ""
    else:
        gstin = raw_gst
        pan = raw_gst[2:12] if len(raw_gst) >= 12 else ""

    cy = y - 28
    for label, val in [
        ("M/S", shop_name),
        ("Address", address[:48]),
        ("Phone", phone),
        ("GSTIN", gstin),
        ("PAN", pan),
        ("State", "Tamil Nadu (33)"),
        ("Place of Supply", "Tamil Nadu (33)"),
    ]:
        c.setFont("Helvetica-Bold", 8)
        c.drawString(margin_x + 6, cy, label)
        c.setFont("Helvetica", 8)
        if val:
            c.drawString(margin_x + 76, cy, val)
        cy -= 12

    inv_date, due_date = _compute_invoice_and_due_dates(billing_month)
    iy = y - 14
    c.setFont("Helvetica-Bold", 8.5)
    c.drawString(mid_x + 6, iy, "Invoice No.")
    c.drawString(mid_x + 78, iy, str(invoice_no))
    c.drawString(right_x - 125, iy, "Invoice Date")
    c.setFont("Helvetica", 8.5)
    c.drawRightString(right_x - 6, iy, inv_date.strftime("%d-%b-%Y"))

    c.setFont("Helvetica-Bold", 8.5)
    c.drawString(mid_x + 6, iy - 16, "Due Date")
    c.setFont("Helvetica", 8.5)
    c.drawString(mid_x + 78, iy - 16, due_date.strftime("%d-%b-%Y"))

    y -= cust_h + 6

    # --- Line Items Table ---
    raw_gst_fee = bill.get("gst_licensing_fee")
    if raw_gst_fee is None:
        raw_gst_fee = bill.get("gst_fee", 0.0)
    taxable = round(float(raw_gst_fee or 0.0), 2)
    cgst = round(taxable * 0.09, 2)
    sgst = round(taxable * 0.09, 2)
    total_tax = round(cgst + sgst, 2)
    total_after_tax = round(taxable + total_tax, 2)

    col_widths = [
        content_w * 0.06,   # Sr No
        content_w * 0.37,   # Name
        content_w * 0.10,   # HSN
        content_w * 0.11,   # Rate
        content_w * 0.11,   # Taxable
        content_w * 0.07,   # CGST
        content_w * 0.07,   # SGST
        content_w * 0.11,   # Total
    ]
    col_x = [margin_x]
    for cw in col_widths:
        col_x.append(col_x[-1] + cw)

    head_h = 22
    row_h = 46
    tot_h = 20
    table_h = head_h + row_h + tot_h
    c.rect(margin_x, y - table_h, content_w, table_h)
    c.line(margin_x, y - head_h, right_x, y - head_h)
    c.line(margin_x, y - head_h - row_h, right_x, y - head_h - row_h)
    for x in col_x[1:-1]:
        c.line(x, y, x, y - table_h)

    headers = [
        "Sr.",
        "Name of Product / Service",
        "HSN / SAC",
        "Rate",
        "Taxable",
        "CGST 9%",
        "SGST 9%",
        "Total",
    ]
    c.setFont("Helvetica-Bold", 7.8)
    for idx, h_text in enumerate(headers):
        c.drawCentredString((col_x[idx] + col_x[idx + 1]) / 2, y - 14, h_text)

    ry = y - head_h - 14
    c.setFont("Helvetica", 8)
    c.drawCentredString((col_x[0] + col_x[1]) / 2, ry, "1")
    shop_nums = shop.get("shop_numbers") or []
    raw_shop_num = (
        shop.get("shop_number")
        or shop.get("shop_no")
        or shop.get("unit_no")
        or (", ".join(str(n).strip() for n in shop_nums if str(n).strip()) if shop_nums else "")
        or shop.get("shop_numbers_raw")
        or ""
    )
    actual_shop_number = str(raw_shop_num).strip()
    if actual_shop_number.lower().startswith("shop "):
        actual_shop_number = actual_shop_number[5:].strip()
    product_title = (
        f"Chennai Food Town Shop - {actual_shop_number}"
        if actual_shop_number
        else "Chennai Food Town Shop"
    )
    c.setFont("Helvetica-Bold", 8)
    c.drawString(col_x[1] + 4, ry, product_title)
    c.setFont("Helvetica-Oblique", 8)
    c.drawString(col_x[1] + 4, ry - 13, _format_for_month(billing_month))

    c.setFont("Helvetica", 8)
    c.drawCentredString((col_x[2] + col_x[3]) / 2, ry, "997212")
    c.drawRightString(col_x[4] - 4, ry, _fmt_money(taxable))
    c.drawRightString(col_x[5] - 4, ry, _fmt_money(taxable))
    c.drawRightString(col_x[6] - 4, ry, _fmt_money(cgst))
    c.drawRightString(col_x[7] - 4, ry, _fmt_money(sgst))
    c.drawRightString(col_x[8] - 4, ry, _fmt_money(total_after_tax))

    ty = y - head_h - row_h - 13
    c.setFont("Helvetica-Bold", 8.5)
    c.drawCentredString((col_x[1] + col_x[2]) / 2, ty, "Total")
    c.drawRightString(col_x[5] - 4, ty, _fmt_money(taxable))
    c.drawRightString(col_x[6] - 4, ty, _fmt_money(cgst))
    c.drawRightString(col_x[7] - 4, ty, _fmt_money(sgst))
    c.drawRightString(col_x[8] - 4, ty, _fmt_money(total_after_tax))

    y -= table_h + 6

    # --- Bottom Summary + Bank Details + Signatory ---
    split_x = margin_x + content_w * 0.58
    bottom_h = 175
    c.rect(margin_x, y - bottom_h, content_w, bottom_h)
    c.line(split_x, y, split_x, y - bottom_h)

    # Left: Total in words + Bank Details + Terms
    c.line(margin_x, y - 16, split_x, y - 16)
    c.setFont("Helvetica-Bold", 8.5)
    c.drawCentredString((margin_x + split_x) / 2, y - 11.5, "Total in words")
    c.setFont("Helvetica-Bold", 8)
    c.drawCentredString((margin_x + split_x) / 2, y - 31, amount_to_indian_words(total_after_tax))

    c.line(margin_x, y - 42, split_x, y - 42)
    c.setFont("Helvetica-Bold", 8.5)
    c.drawCentredString((margin_x + split_x) / 2, y - 54, "Bank Details")
    c.line(margin_x, y - 59, split_x, y - 59)

    by = y - 72
    for label, val in [
        ("Name", "KOTAK MAHINDRA BANK"),
        ("Branch", "Ekkatuthangal"),
        ("Acc. Number", "4347139836"),
        ("IFSC", "KKBK0008533"),
        ("UPI ID", "9962212722@ybl"),
    ]:
        c.setFont("Helvetica-Bold", 8)
        c.drawString(margin_x + 6, by, label)
        c.setFont("Helvetica", 8)
        c.drawString(margin_x + 76, by, val)
        by -= 12

    c.line(margin_x, y - 134, split_x, y - 134)
    c.setFont("Helvetica-Bold", 8)
    c.drawString(margin_x + 6, y - 145, "Terms and Conditions")
    c.setFont("Helvetica", 7.2)
    c.drawString(margin_x + 6, y - 155, "Subject to our home Jurisdiction.")
    c.drawString(margin_x + 6, y - 163, "Our Responsibility Ceases as soon as goods leaves our Premises.")
    c.drawString(margin_x + 6, y - 171, "Goods once sold will not taken back. Delivery Ex-Premises.")

    # Right: Tax Summary & Signatory
    sum_rows = [
        ("Taxable Amount", _fmt_money(taxable)),
        ("Add : CGST", _fmt_money(cgst)),
        ("Add : SGST", _fmt_money(sgst)),
        ("Total Tax", _fmt_money(total_tax)),
        ("Total Amount After Tax", f"Rs. {_fmt_money(total_after_tax)}"),
    ]
    sy = y - 14
    for s_label, s_val in sum_rows:
        c.setFont("Helvetica-Bold", 8)
        c.drawString(split_x + 6, sy, s_label)
        c.drawRightString(right_x - 6, sy, s_val)
        c.line(split_x, sy - 5, right_x, sy - 5)
        sy -= 18

    c.setFont("Helvetica", 7.5)
    c.drawRightString(right_x - 6, y - 98, "(E & O.E.)")
    c.setFont("Helvetica", 7.0)
    c.drawCentredString(
        (split_x + right_x) / 2,
        y - 111,
        "Certified that the particulars given above are true and correct.",
    )
    c.setFont("Helvetica-Bold", 8.5)
    c.drawCentredString((split_x + right_x) / 2, y - 124, "For CHENNAI FOOD TOWN")

    # Authorised Signature Image (fallback to vector flourish if asset missing)
    sig_cx = (split_x + right_x) / 2
    if SIGNATURE_PATH.exists():
        sig_w, sig_h = 95, 38
        c.drawImage(
            ImageReader(str(SIGNATURE_PATH)),
            sig_cx - sig_w / 2,
            y - 160,
            width=sig_w,
            height=sig_h,
            preserveAspectRatio=True,
            anchor="c",
            mask="auto",
        )
    else:
        sig_y = y - 146
        c.saveState()
        c.setStrokeColor(colors.HexColor("#1e293b"))
        c.setLineWidth(1.1)
        c.bezier(sig_cx - 24, sig_y - 4, sig_cx - 10, sig_y + 14, sig_cx + 4, sig_y - 10, sig_cx + 24, sig_y + 6)
        c.restoreState()

    c.setFont("Helvetica", 8)
    c.drawCentredString((split_x + right_x) / 2, y - 166, "Authorised Signatory")

    c.showPage()
    c.save()

    date_slug = inv_date.strftime("%d-%m-%y")
    filename = f"Invoice_{invoice_no}-{_slugify(shop_name)}-{date_slug}.pdf"
    return buf.getvalue(), filename
