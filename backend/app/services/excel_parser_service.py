from datetime import date
from difflib import SequenceMatcher
from pathlib import Path
import re
from typing import Any, Optional

import openpyxl
from pymongo.database import Database

from ..database.collections import (
    UPLOAD_HISTORY_COLLECTION,
    ensure_upload_history_indexes,
)
from ..models.bill_model import MONTHLY_BILLS_COLLECTION, ensure_bill_indexes
from ..models.common import parse_object_id, serialize_mongo_doc
from ..models.eb_model import (
    DEFAULT_UNIT_RATE,
    EB_READINGS_COLLECTION,
    build_eb_document,
    compute_meter_entry,
    ensure_eb_indexes,
)
from ..models.shop_model import (
    SHOPS_COLLECTION,
    build_shop_document,
    ensure_shop_indexes,
    serialize_shop,
)
from ..utils.date_helpers import utc_now
from ..utils.parsers import (
    clean_optional_billing_month,
    format_excel_cell_str,
    is_email_value,
    is_gstin_value,
    is_phone_value,
    is_shop_number_value,
    normalize_billing_month,
    normalize_compact_header,
    normalize_percentage,
    normalize_shop_name,
    parse_shop_numbers,
    safe_float,
    safe_int,
    safe_optional_float,
    safe_str,
)
from .billing_service import (
    _clamp_payments_to_charges,
    _get_prior_outstanding_balance,
    calculate_monthly_bill_fields,
    record_bill_revision,
)
from .exceptions import ExcelParsingError, ValidationError


def _norm_header(val: Any) -> str:
    text = safe_str(val) or ""
    return re.sub(r"\s+", " ", text.lower()).strip()


def _find_sheet(workbook: openpyxl.Workbook, target_name: str) -> Optional[Any]:
    target_lower = target_name.lower()
    for name in workbook.sheetnames:
        if name.strip().lower() == target_lower:
            return workbook[name]
    return None


def _find_calculation_sheet(workbook: openpyxl.Workbook) -> Optional[Any]:
    exact = _find_sheet(workbook, "Jan-Calculation")
    if exact is not None:
        return exact
    for name in workbook.sheetnames:
        if "calculation" in name.strip().lower():
            return workbook[name]
    return None


class _ShopMatcher:
    """Resolve cross-sheet shop references to canonical Profile shops."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self.shops: list[dict[str, Any]] = [
            serialize_shop(doc) for doc in db[SHOPS_COLLECTION].find()
        ]

    def match(
        self,
        *,
        raw_name: Optional[str],
        raw_shop_no: Optional[str],
        raw_sno: Optional[int],
        sheet_name: str,
        warnings: list[str],
        prefer_shop_number: bool = False,
    ) -> Optional[dict[str, Any]]:
        norm_raw = normalize_shop_name(raw_name)
        matched: Optional[dict[str, Any]] = None

        def _match_by_shop_number() -> Optional[dict[str, Any]]:
            num_candidate = raw_shop_no
            if not num_candidate and raw_name:
                cleaned_raw_name = str(raw_name).strip()
                if is_shop_number_value(cleaned_raw_name):
                    num_candidate = cleaned_raw_name
            if num_candidate:
                parsed_nums = set(parse_shop_numbers(num_candidate))
                if parsed_nums:
                    for shop in self.shops:
                        shop_nums = set(shop.get("shop_numbers", []))
                        if shop_nums and parsed_nums == shop_nums:
                            return shop
                    for shop in self.shops:
                        shop_nums = set(shop.get("shop_numbers", []))
                        if shop_nums and parsed_nums.issubset(shop_nums):
                            return shop
            return None

        def _match_by_name() -> Optional[dict[str, Any]]:
            if norm_raw:
                for shop in self.shops:
                    candidates = [shop["shop_name"], *shop.get("aliases", [])]
                    if any(normalize_shop_name(c) == norm_raw for c in candidates):
                        return shop
            return None

        if prefer_shop_number:
            matched = _match_by_shop_number() or _match_by_name()
        else:
            matched = _match_by_name() or _match_by_shop_number()

        if matched is None and raw_sno is not None:
            for shop in self.shops:
                if shop.get("sno") == raw_sno:
                    matched = shop
                    break

        # 3. Fuzzy string similarity fallback (>= 0.75)
        if matched is None and norm_raw:
            best_score = 0.0
            best_shop: Optional[dict[str, Any]] = None
            for shop in self.shops:
                for candidate in [shop["shop_name"], *shop.get("aliases", [])]:
                    score = SequenceMatcher(
                        None, norm_raw, normalize_shop_name(candidate)
                    ).ratio()
                    if score > best_score:
                        best_score = score
                        best_shop = shop
            if best_shop is not None and best_score >= 0.75:
                matched = best_shop

        if matched is None:
            warnings.append(
                f"Sheet '{sheet_name}': Could not match shop '{raw_name or ''}' "
                f"(SNO={raw_sno}) to any Profile shop; row skipped."
            )
            return None

        # Record alias and warning if name variant differs from canonical shop_name
        cleaned_raw = safe_str(raw_name)
        looks_like_shop_no = bool(
            cleaned_raw
            and re.fullmatch(
                r"(?:(?:shop|stall|unit)\s*[-:#]?\s*)?\d+[a-zA-Z]?",
                cleaned_raw,
                re.IGNORECASE,
            )
        )
        if (
            cleaned_raw
            and not looks_like_shop_no
            and normalize_shop_name(cleaned_raw) != normalize_shop_name(matched["shop_name"])
        ):
            aliases = list(matched.get("aliases", []))
            if cleaned_raw not in aliases:
                aliases.append(cleaned_raw)
                matched["aliases"] = aliases
                self.db[SHOPS_COLLECTION].update_one(
                    {"shop_name": matched["shop_name"]},
                    {"$set": {"aliases": aliases, "updated_at": utc_now()}},
                )
            warnings.append(
                f"Sheet '{sheet_name}': Matched shop name '{cleaned_raw}' "
                f"to Profile shop '{matched['shop_name']}'."
            )

        return matched


def _parse_profile_sheet(
    db: Database,
    sheet: Any,
) -> dict[str, int]:
    """Parse Profile sheet and upsert valid shop rows into shops collection by unique shop_number."""
    ensure_shop_indexes(db)
    rows = list(sheet.iter_rows(values_only=True))
    header_idx: Optional[int] = None
    col_map: dict[str, int] = {}

    for idx, row in enumerate(rows[:10]):
        headers = [_norm_header(cell) for cell in row]
        if any(h in {"sno", "s.no", "s no"} for h in headers) and any(
            "shop name" in h for h in headers
        ):
            header_idx = idx
            for c_idx, h in enumerate(headers):
                if h and h not in col_map:
                    col_map[h] = c_idx
            break

    if header_idx is None:
        raise ExcelParsingError("Could not locate header row in 'Profile' sheet.")

    def _get_col(row: tuple[Any, ...], *names: str) -> Any:
        for name in names:
            if name in col_map and col_map[name] < len(row):
                return row[col_map[name]]
        return None

    created_count = 0
    updated_count = 0
    skipped_count = 0
    existing_by_shop_num: dict[str, dict[str, Any]] = {}
    existing_by_norm: dict[str, dict[str, Any]] = {}
    for doc in db[SHOPS_COLLECTION].find():
        norm_key = normalize_shop_name(doc.get("shop_name"))
        if norm_key:
            existing_by_norm[norm_key] = doc
        doc_nums = doc.get("shop_numbers") or parse_shop_numbers(doc.get("shop_numbers_raw"))
        for num in doc_nums:
            num_key = str(num).strip().lower()
            if num_key:
                existing_by_shop_num[num_key] = doc

    for row in rows[header_idx + 1 :]:
        sno = safe_int(_get_col(row, "sno", "s.no", "s no"))
        shop_name = safe_str(_get_col(row, "shop name"))
        # Strict filter: ignore bottom/side reference tables or non-shop blocks
        if sno is None or sno < 1 or not shop_name:
            if any(cell is not None and str(cell).strip() for cell in row) and (sno is not None and sno >= 1):
                skipped_count += 1
            continue

        shop_numbers_raw = safe_str(_get_col(row, "shop number", "tpk shop no")) or ""
        parsed_nums = parse_shop_numbers(shop_numbers_raw)
        norm_name = normalize_shop_name(shop_name)

        existing: Optional[dict[str, Any]] = None
        for num in parsed_nums:
            existing = existing_by_shop_num.get(num.lower())
            if existing is not None:
                break
        if existing is None:
            existing = existing_by_norm.get(norm_name)

        aliases = list(existing.get("aliases", [])) if existing else []
        if (
            existing is not None
            and existing.get("shop_name")
            and normalize_shop_name(existing.get("shop_name")) != norm_name
            and existing.get("shop_name") not in aliases
        ):
            aliases.append(existing["shop_name"])

        doc = build_shop_document(
            sno=sno,
            shop_name=shop_name,
            shop_numbers_raw=shop_numbers_raw,
            agreement_date=_get_col(row, "agreement date"),
            gst_number=safe_str(_get_col(row, "gst number")),
            owner_name=safe_str(_get_col(row, "name")),
            owner_id_proof=safe_str(_get_col(row, "id")),
            address=safe_str(_get_col(row, "address")),
            contact_number=safe_str(_get_col(row, "contact number")),
            email_id=safe_str(_get_col(row, "email id")),
            menu_highlights=safe_str(_get_col(row, "shop name and menu highlights")),
            shop_size=safe_str(_get_col(row, "shop size")),
            advance_amount=safe_float(_get_col(row, "adv", "advance"), default=0.0),
            fixed_rs_licensing_fee=safe_float(
                _get_col(
                    row,
                    "rent / licensing fee",
                    "rent/licensing fee",
                    "mg & licensing fee",
                ),
                default=0.0,
            ),
            revenue_share_percent=normalize_percentage(
                _get_col(row, "revenue share"),
                default=0.0,
            ),
            default_gst_licensing_fee=safe_float(_get_col(row, "gst"), default=0.0),
            default_maintenance=safe_optional_float(_get_col(row, "maintenance")),
            aliases=aliases,
        )

        if existing is not None:
            doc["created_at"] = existing.get("created_at", doc["created_at"])
            db[SHOPS_COLLECTION].update_one({"_id": existing["_id"]}, {"$set": doc})
            doc["_id"] = existing["_id"]
            existing_by_norm[norm_name] = doc
            for num in parsed_nums:
                existing_by_shop_num[num.lower()] = doc
            updated_count += 1
        else:
            res = db[SHOPS_COLLECTION].insert_one(doc)
            doc["_id"] = res.inserted_id
            existing_by_norm[norm_name] = doc
            for num in parsed_nums:
                existing_by_shop_num[num.lower()] = doc
            created_count += 1

    return {
        "shops_upserted": created_count + updated_count,
        "created_count": created_count,
        "updated_count": updated_count,
        "skipped_count": skipped_count,
    }


def _parse_eb_sno_key(val: Any) -> Optional[tuple[int, Optional[int], str]]:
    """
    Parse EB sheet SNO cell into (parent_sno, sub_index_or_none, canonical_key).
    Examples: 1 -> (1, None, '1'), 1.1 -> (1, 1, '1.1'), '1.2' -> (1, 2, '1.2').
    """
    if val is None or isinstance(val, bool):
        return None
    text = str(val).strip()
    if not text:
        return None
    if re.fullmatch(r"\d+(?:\.0+)?", text):
        parent = int(float(text))
        return parent, None, str(parent)
    sub_match = re.fullmatch(r"(\d+)\.(\d+)", text)
    if sub_match:
        parent = int(sub_match.group(1))
        sub_idx = int(sub_match.group(2))
        return parent, sub_idx, f"{parent}.{sub_idx}"
    return None


def _identify_eb_section(headers: list[str]) -> Optional[str]:
    joined = " ".join(headers)
    if "manual entry" in joined:
        return "manual_entry"
    if "no of units" in joined or "units" in joined:
        return "no_of_units"
    if "price" in joined:
        return "price"
    return None


def _parse_eb_sheet(
    db: Database,
    sheet: Any,
    matcher: _ShopMatcher,
    warnings: list[str],
) -> int:
    """Parse stacked EB sheet sections (Manual Entry, No of Units, Price) and upsert eb_readings."""
    ensure_eb_indexes(db)
    rows = list(sheet.iter_rows(values_only=True))

    sections: dict[str, dict[str, Any]] = {}
    current_section_name: Optional[str] = None

    for row in rows:
        headers = [_norm_header(cell) for cell in row]
        sno_col = next((i for i, h in enumerate(headers) if h in {"sno", "s.no", "s no"}), None)
        shop_col = next(
            (i for i, h in enumerate(headers) if "shop for" in h or h == "shop name"),
            None,
        )

        if sno_col is not None and shop_col is not None:
            section_kind = _identify_eb_section(headers) or "manual_entry"
            month_cols: list[tuple[int, str]] = []
            for c_idx in range(shop_col + 1, len(row)):
                month_str = normalize_billing_month(row[c_idx])
                if month_str:
                    month_cols.append((c_idx, month_str))
            current_section_name = section_kind
            sections[section_kind] = {
                "sno_col": sno_col,
                "shop_col": shop_col,
                "month_cols": month_cols,
                "rows": [],
            }
            continue

        if current_section_name is not None:
            sections[current_section_name]["rows"].append(row)

    manual = sections.get("manual_entry")
    if not manual or not manual["month_cols"]:
        warnings.append("Sheet 'EB': No Manual Entry monthly columns found; skipped.")
        return 0

    # Index No of Units and Price sections by (sno_key, month)
    units_lookup: dict[tuple[str, str], float] = {}
    if "no_of_units" in sections:
        sec = sections["no_of_units"]
        for row in sec["rows"]:
            parsed_sno = _parse_eb_sno_key(
                row[sec["sno_col"]] if sec["sno_col"] < len(row) else None
            )
            if not parsed_sno:
                continue
            _, _, sno_key = parsed_sno
            for c_idx, month_str in sec["month_cols"]:
                if c_idx < len(row):
                    val = safe_optional_float(row[c_idx])
                    if val is not None:
                        units_lookup[(sno_key, month_str)] = val

    price_lookup: dict[tuple[str, str], float] = {}
    if "price" in sections:
        sec = sections["price"]
        for row in sec["rows"]:
            parsed_sno = _parse_eb_sno_key(
                row[sec["sno_col"]] if sec["sno_col"] < len(row) else None
            )
            if not parsed_sno:
                continue
            _, _, sno_key = parsed_sno
            for c_idx, month_str in sec["month_cols"]:
                if c_idx < len(row):
                    val = safe_optional_float(row[c_idx])
                    if val is not None:
                        price_lookup[(sno_key, month_str)] = val

    # Group Manual Entry rows by parent_sno
    grouped: dict[int, dict[str, Any]] = {}
    for row in manual["rows"]:
        sno_val = row[manual["sno_col"]] if manual["sno_col"] < len(row) else None
        shop_val = safe_str(row[manual["shop_col"]] if manual["shop_col"] < len(row) else None)
        parsed_sno = _parse_eb_sno_key(sno_val)
        if not parsed_sno:
            continue
        parent_sno, sub_idx, sno_key = parsed_sno
        group = grouped.setdefault(
            parent_sno,
            {"shop_name": None, "summary_row": None, "sub_rows": []},
        )
        if sub_idx is None:
            group["shop_name"] = shop_val or group["shop_name"]
            group["summary_row"] = (sno_key, row)
        else:
            if group["shop_name"] is None and shop_val:
                group["shop_name"] = shop_val
            group["sub_rows"].append((sub_idx, sno_key, row))

    upserted = 0
    month_cols = manual["month_cols"]

    for parent_sno, group in grouped.items():
        matched_shop = matcher.match(
            raw_name=group["shop_name"],
            raw_shop_no=None,
            raw_sno=parent_sno,
            sheet_name=sheet.title,
            warnings=warnings,
        )
        if matched_shop is None:
            continue

        sub_meter_rows: list[tuple[str, str, str, tuple[Any, ...]]] = [
            (
                f"main_{sub_idx}",
                f"Main Meter Reading - {sub_idx}",
                sno_key,
                row,
            )
            for sub_idx, sno_key, row in sorted(group["sub_rows"], key=lambda x: x[0])
        ]
        main_summary_entry: Optional[tuple[str, str, str, tuple[Any, ...]]] = None
        if group["summary_row"] is not None:
            sno_key, row = group["summary_row"]
            main_summary_entry = ("main_1", "Main Meter Reading - 1", sno_key, row)

        if not sub_meter_rows and main_summary_entry is None:
            continue

        agreement_start_month = (
            normalize_billing_month(matched_shop["agreement_date"])
            if matched_shop.get("agreement_date")
            else None
        )
        prev_by_meter: dict[str, Optional[float]] = {}

        for col_idx, month_str in month_cols:
            # Skip / clear any EB columns earlier than the shop's agreement_date month
            if agreement_start_month is not None and month_str < agreement_start_month:
                db[EB_READINGS_COLLECTION].delete_one(
                    {"shop_id": matched_shop["id"], "billing_month": month_str}
                )
                continue

            # Prefer sub-meter rows when they contain numeric readings for this month;
            # otherwise fall back to the main shop row's cumulative Manual Entry reading.
            has_sub_readings = any(
                safe_optional_float(row[col_idx] if col_idx < len(row) else None) is not None
                for _, _, _, row in sub_meter_rows
            )
            if has_sub_readings:
                active_rows = sub_meter_rows
            elif main_summary_entry is not None:
                active_rows = [main_summary_entry]
            else:
                continue

            meters_for_month: list[dict[str, Any]] = []
            shop_month_rate = DEFAULT_UNIT_RATE

            for meter_id, meter_name, sno_key, row in active_rows:
                curr_val = safe_optional_float(row[col_idx] if col_idx < len(row) else None)
                if curr_val is None:
                    continue

                prev_val = prev_by_meter.get(meter_id)
                if prev_val is None:
                    sheet_units = units_lookup.get((sno_key, month_str))
                    if sheet_units is not None and 0 < sheet_units <= curr_val:
                        prev_val = round(curr_val - sheet_units, 2)
                    else:
                        prev_val = 0.0
                prev_by_meter[meter_id] = curr_val

                units_val = max(0.0, curr_val - prev_val)
                rate = DEFAULT_UNIT_RATE
                price_cell = price_lookup.get((sno_key, month_str))
                if price_cell is None:
                    price_cell = price_lookup.get((str(parent_sno), month_str))
                if price_cell is not None and price_cell > 0:
                    if price_cell <= 100:
                        rate = price_cell
                    elif units_val > 0:
                        rate = round(price_cell / units_val, 2)
                shop_month_rate = rate

                meters_for_month.append(
                    compute_meter_entry(
                        meter_id=meter_id,
                        meter_name=meter_name,
                        meter_type="main",
                        previous_reading=prev_val,
                        current_reading=curr_val,
                        unit_rate=rate,
                    )
                )

            if not meters_for_month:
                continue

            doc = build_eb_document(
                shop_id=matched_shop["id"],
                shop_name=matched_shop["shop_name"],
                billing_month=month_str,
                meters=meters_for_month,
                unit_rate=shop_month_rate,
            )
            existing = db[EB_READINGS_COLLECTION].find_one(
                {"shop_id": matched_shop["id"], "billing_month": month_str}
            )
            if existing is not None:
                doc["created_at"] = existing.get("created_at", doc["created_at"])
                db[EB_READINGS_COLLECTION].update_one(
                    {"_id": existing["_id"]},
                    {"$set": doc},
                )
            else:
                db[EB_READINGS_COLLECTION].insert_one(doc)
            upserted += 1

    return upserted


def _parse_calculation_sheet(
    db: Database,
    sheet: Any,
    billing_month: str,
    matcher: _ShopMatcher,
    warnings: list[str],
    alerts: list[str],
) -> int:
    """Parse monthly calculation sheet (e.g. Jan-Calculation) into monthly_bills."""
    ensure_bill_indexes(db)
    rows = list(sheet.iter_rows(values_only=True))
    header_idx: Optional[int] = None
    col_map: dict[str, int] = {}

    for idx, row in enumerate(rows[:10]):
        headers = [_norm_header(cell) for cell in row]
        if any("shop for" in h for h in headers) and any(
            h in {"sno", "s.no", "s no", "tpk shop no"} for h in headers
        ):
            header_idx = idx
            for c_idx, h in enumerate(headers):
                if h and h not in col_map:
                    col_map[h] = c_idx
            break

    if header_idx is None:
        warnings.append(
            f"Sheet '{sheet.title}': Could not locate header row; skipped bills import."
        )
        return 0

    def _get_col(row: tuple[Any, ...], *names: str) -> Any:
        for name in names:
            if name in col_map and col_map[name] < len(row):
                return row[col_map[name]]
        return None

    upserted = 0
    now = utc_now()

    for row in rows[header_idx + 1 :]:
        sno = safe_int(_get_col(row, "sno", "s.no", "s no"))
        raw_shop_no = safe_str(_get_col(row, "tpk shop no", "shop number"))
        raw_name = safe_str(_get_col(row, "shop for", "shop name"))

        if sno is None or sno < 1 or not raw_name:
            continue
        if normalize_shop_name(raw_name) == "total":
            continue

        matched_shop = matcher.match(
            raw_name=raw_name,
            raw_shop_no=raw_shop_no,
            raw_sno=sno,
            sheet_name=sheet.title,
            warnings=warnings,
        )
        if matched_shop is None:
            continue

        sid = matched_shop["id"]
        eb_doc = db[EB_READINGS_COLLECTION].find_one(
            {"shop_id": sid, "billing_month": billing_month}
        )
        sheet_eb = safe_optional_float(_get_col(row, "eb charges", "eb"))
        if eb_doc is not None and float(eb_doc.get("total_eb_charges", 0.0)) > 0:
            eb_charges = float(eb_doc["total_eb_charges"])
        else:
            eb_charges = sheet_eb if sheet_eb is not None else 0.0

        gst_fee = safe_float(
            _get_col(row, "gst licensing fee", "gst"),
            default=float(matched_shop.get("default_gst_licensing_fee", 0.0)),
        )
        sheet_rs_fee = safe_optional_float(
            _get_col(
                row,
                "mg & licensing fee",
                "rs & licensing fee",
                "rs licensing fee",
                "mg licensing fee",
            )
        )
        sheet_sales = safe_float(_get_col(row, "monthly sales", "sales"), default=0.0)
        maintenance = safe_optional_float(_get_col(row, "maintenance"))
        if maintenance is None:
            maintenance = matched_shop.get("default_maintenance")

        calculated = calculate_monthly_bill_fields(
            shop_name=matched_shop["shop_name"],
            billing_month=billing_month,
            monthly_sales=sheet_sales,
            fixed_rs_licensing_fee=float(matched_shop.get("fixed_rs_licensing_fee", 0.0)),
            revenue_share_percent=float(matched_shop.get("revenue_share_percent", 0.0)),
            gst_licensing_fee=gst_fee,
            maintenance=maintenance,
            eb_charges=eb_charges,
            previous_outstandings=safe_float(
                _get_col(
                    row,
                    "previous outstandings(if any)",
                    "previous outstandings (if any)",
                    "previous outstandings",
                ),
                default=0.0,
            ),
            eb_paid_online=safe_float(
                _get_col(row, "eb paid(online)", "eb paid (online)", "eb paid online"),
                default=0.0,
            ),
            paid_acc_and_cash=safe_float(
                _get_col(row, "paid (acc & cash)", "paid(acc & cash)", "paid acc & cash"),
                default=0.0,
            ),
            paid_gst=safe_float(_get_col(row, "paid (gst)", "paid(gst)", "paid gst"), default=0.0),
            rs_licensing_fee_override=sheet_rs_fee if sheet_sales <= 0 else None,
        )

        bill_doc = {
            "sno": matched_shop.get("sno"),
            "shop_id": sid,
            "shop_name": matched_shop["shop_name"],
            "shop_numbers": matched_shop.get("shop_numbers", []),
            "billing_month": billing_month,
            **calculated,
            "updated_at": now,
        }

        existing = db[MONTHLY_BILLS_COLLECTION].find_one(
            {"shop_id": sid, "billing_month": billing_month}
        )
        if existing is not None:
            bill_doc["created_at"] = existing.get("created_at", now)
            db[MONTHLY_BILLS_COLLECTION].update_one(
                {"_id": existing["_id"]},
                {"$set": bill_doc},
            )
            saved_bill = db[MONTHLY_BILLS_COLLECTION].find_one({"_id": existing["_id"]})
        else:
            bill_doc["created_at"] = now
            res = db[MONTHLY_BILLS_COLLECTION].insert_one(bill_doc)
            saved_bill = db[MONTHLY_BILLS_COLLECTION].find_one({"_id": res.inserted_id})

        if saved_bill is not None:
            record_bill_revision(db, saved_bill)

        if calculated["maintenance_missing_alert"] and calculated["alert_message"]:
            alerts.append(calculated["alert_message"])
        upserted += 1

    return upserted


def parse_and_import_excel(
    db: Database,
    file_path: Path,
    billing_month: Optional[str] = None,
    source_filename: Optional[str] = None,
) -> dict[str, Any]:
    """
    Parse Profile, EB, and Calculation sheets from an Excel workbook,
    upserting shops, eb_readings, and monthly_bills with cross-sheet matching warnings
    and missing-maintenance popup alerts.
    """
    cleaned_month = clean_optional_billing_month(billing_month)
    resolved_explicit_month: Optional[str] = None
    if cleaned_month is not None:
        resolved_explicit_month = normalize_billing_month(cleaned_month)
        if resolved_explicit_month is None:
            raise ValidationError(
                f"Invalid billing_month '{billing_month}'. Use YYYY-MM format."
            )

    workbook: Optional[openpyxl.Workbook] = None
    try:
        workbook = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
    except Exception as exc:
        raise ExcelParsingError(f"Failed to read Excel file: {exc}") from exc

    warnings: list[str] = []
    alerts: list[str] = []

    try:
        profile_sheet = _find_sheet(workbook, "Profile")
        if profile_sheet is None:
            raise ExcelParsingError("Missing required 'Profile' sheet in Excel workbook.")

        profile_stats = _parse_profile_sheet(db, profile_sheet)
        shops_upserted = profile_stats["shops_upserted"]
        matcher = _ShopMatcher(db)

        eb_sheet = _find_sheet(workbook, "EB")
        eb_records_upserted = (
            _parse_eb_sheet(db, eb_sheet, matcher, warnings)
            if eb_sheet is not None
            else 0
        )
        if eb_sheet is None:
            warnings.append("Sheet 'EB' not found in workbook; skipped EB import.")

        calc_sheet = _find_calculation_sheet(workbook)
        if calc_sheet is not None:
            calc_rows = list(calc_sheet.iter_rows(values_only=True))
            target_month = (
                resolved_explicit_month
                or normalize_billing_month(calc_sheet.title, default_year=2026)
                or _detect_month_from_sheet_cells(calc_rows)
                or normalize_billing_month(source_filename)
                or _get_latest_existing_billing_month(db)
                or "2026-01"
            )
            bills_upserted = _parse_calculation_sheet(
                db, calc_sheet, target_month, matcher, warnings, alerts
            )
        else:
            target_month = (
                resolved_explicit_month
                or normalize_billing_month(source_filename)
                or _get_latest_existing_billing_month(db)
                or date.today().strftime("%Y-%m")
            )
            bills_upserted = 0
            warnings.append(
                "Calculation sheet (e.g. 'Jan-Calculation') not found; skipped bills import."
            )
    finally:
        if workbook is not None:
            workbook.close()

    return {
        "status": "success",
        "billing_month": target_month,
        "shops_upserted": shops_upserted,
        "created_count": profile_stats["created_count"],
        "updated_count": profile_stats["updated_count"],
        "skipped_count": profile_stats["skipped_count"],
        "eb_records_upserted": eb_records_upserted,
        "bills_upserted": bills_upserted,
        "warnings": warnings,
        "alerts": alerts,
    }


def record_upload_history(
    db: Database,
    *,
    filename: str,
    import_result: dict[str, Any],
) -> int:
    """Persist an Excel upload log into upload_history and return total_uploads."""
    ensure_upload_history_indexes(db)
    doc = {
        "filename": filename,
        "uploaded_at": utc_now().isoformat(),
        "billing_month": import_result["billing_month"],
        "shops_upserted": int(import_result["shops_upserted"]),
        "eb_records_upserted": int(import_result["eb_records_upserted"]),
        "bills_upserted": int(import_result["bills_upserted"]),
    }
    db[UPLOAD_HISTORY_COLLECTION].insert_one(doc)
    return int(db[UPLOAD_HISTORY_COLLECTION].count_documents({}))


def get_upload_history(db: Database) -> dict[str, Any]:
    """Return persisted upload count and upload logs sorted newest-first."""
    collection = db[UPLOAD_HISTORY_COLLECTION]
    total_uploads = int(collection.count_documents({}))
    cursor = collection.find().sort("uploaded_at", -1)
    uploads = [serialize_mongo_doc(doc) for doc in cursor]
    return {
        "total_uploads": total_uploads,
        "uploads": uploads,
    }


_EXTRA_COMPACT_PROFILE_HEADER_MAP: dict[str, str] = {
    "email": "email_id",
    "mail": "email_id",
    "shopmail": "email_id",
    "shopemail": "email_id",
    "emailid": "email_id",
    "emailaddress": "email_id",
    "ownermail": "email_id",
    "contact": "contact_number",
    "phone": "contact_number",
    "mobile": "contact_number",
    "contactnumber": "contact_number",
    "phonenumber": "contact_number",
    "mobileno": "contact_number",
    "shopphone": "contact_number",
    "contactno": "contact_number",
    "phoneno": "contact_number",
    "gst": "gst_number",
    "gstin": "gst_number",
    "gstnumber": "gst_number",
    "gstno": "gst_number",
    "idproof": "owner_id_proof",
    "owneridproof": "owner_id_proof",
    "aadhar": "owner_id_proof",
    "aadhaar": "owner_id_proof",
    "aadharnumber": "owner_id_proof",
    "aadhaarnumber": "owner_id_proof",
    "kyc": "owner_id_proof",
    "pan": "owner_id_proof",
    "id": "owner_id_proof",
    "owner": "owner_name",
    "ownername": "owner_name",
    "proprietor": "owner_name",
    "tenant": "owner_name",
    "name": "owner_name",
    "address": "address",
    "shopaddress": "address",
    "location": "address",
    "menuhighlights": "menu_highlights",
    "shopnameandmenuhighlights": "menu_highlights",
    "menu": "menu_highlights",
    "shopsize": "shop_size",
    "size": "shop_size",
}

_EXTRA_SALES_HEADERS = {"monthlysales", "sales", "totalsales", "turnover", "revenue"}
_EXTRA_MONTH_HEADERS = {
    "month",
    "billingmonth",
    "salesmonth",
    "date",
    "salesdate",
    "billingdate",
    "period",
}
_EXTRA_SHOP_NAME_HEADERS = {"shopname", "storename", "shopfor", "shop", "outlet"}
_EXTRA_SHOP_NO_HEADERS = {"shopno", "shopnumber", "shopnumbers", "tpkshopno", "stallno", "stall", "unit", "unitno"}
_EXTRA_SNO_HEADERS = {"sno"}


def _classify_column_by_content(
    samples: list[Any],
    known_shop_names: set[str],
) -> Optional[str]:
    """
    Stage B content-pattern classifier.
    Returns one of: 'email_id', 'contact_number', 'gst_number',
    'shop_numbers', 'shop_name', or None if unclassified.
    """
    non_empty = [s for s in samples if format_excel_cell_str(s) is not None]
    if not non_empty:
        return None
    total = len(non_empty)

    if sum(1 for v in non_empty if is_email_value(v)) / total >= 0.5:
        return "email_id"
    if sum(1 for v in non_empty if is_phone_value(v)) / total >= 0.5:
        return "contact_number"
    if sum(1 for v in non_empty if is_gstin_value(v)) / total >= 0.5:
        return "gst_number"
    if sum(1 for v in non_empty if is_shop_number_value(v)) / total >= 0.5:
        return "shop_numbers"
    if known_shop_names:
        if (
            sum(
                1
                for v in non_empty
                if normalize_shop_name(format_excel_cell_str(v)) in known_shop_names
            )
            / total
            >= 0.5
        ):
            return "shop_name"
    return None


def _detect_month_from_sheet_cells(
    rows: list[tuple[Any, ...]],
    max_rows: int = 5,
    header_row_idx: Optional[int] = None,
) -> Optional[str]:
    """Scan top title/banner rows of a sheet for a month/year indicator (e.g. 'Sales Report - January 2026')."""
    for r_idx, row in enumerate(rows[:max_rows]):
        if header_row_idx is not None and r_idx == header_row_idx:
            continue
        for cell in row:
            if cell is None:
                continue
            parsed = normalize_billing_month(cell)
            if parsed:
                return parsed
    return None


def _get_latest_existing_billing_month(db: Database) -> Optional[str]:
    """Return the latest billing_month present in monthly_bills (or eb_readings), if any."""
    months = [
        doc.get("billing_month")
        for doc in db[MONTHLY_BILLS_COLLECTION].find()
        if isinstance(doc.get("billing_month"), str) and doc.get("billing_month")
    ]
    if months:
        return max(months)
    eb_months = [
        doc.get("billing_month")
        for doc in db[EB_READINGS_COLLECTION].find()
        if isinstance(doc.get("billing_month"), str) and doc.get("billing_month")
    ]
    return max(eb_months) if eb_months else None


def parse_and_merge_extra_excel(
    db: Database,
    file_path: Path,
    billing_month: Optional[str] = None,
    source_filename: Optional[str] = None,
) -> dict[str, Any]:
    """
    Parse supplementary Excel sheet(s) containing missing shop profile fields
    (non-destructive merge) and/or Monthly Sales data with automatic month detection
    from row Month/Date columns, sheet names, title cells, filename, or latest billing month.
    """
    cleaned_month = clean_optional_billing_month(billing_month)
    resolved_explicit_month: Optional[str] = None
    if cleaned_month is not None:
        resolved_explicit_month = normalize_billing_month(cleaned_month)
        if resolved_explicit_month is None:
            raise ValidationError(
                f"Invalid billing_month '{billing_month}'. Use YYYY-MM format."
            )

    fallback_month = (
        resolved_explicit_month
        or normalize_billing_month(source_filename)
        or _get_latest_existing_billing_month(db)
        or date.today().strftime("%Y-%m")
    )

    workbook: Optional[openpyxl.Workbook] = None
    try:
        workbook = openpyxl.load_workbook(file_path, read_only=True, data_only=True)
    except Exception as exc:
        raise ExcelParsingError(f"Failed to read Excel file: {exc}") from exc

    ensure_bill_indexes(db)
    matcher = _ShopMatcher(db)
    known_shop_names: set[str] = set()
    for s in matcher.shops:
        for candidate in [s["shop_name"], *s.get("aliases", [])]:
            norm = normalize_shop_name(candidate)
            if norm:
                known_shop_names.add(norm)

    updated_shop_ids: set[str] = set()
    sales_bills_updated = 0
    detected_mappings: list[str] = []
    updated_details: list[str] = []
    unmatched_shops: list[str] = []
    alerts: list[str] = []
    detected_months: set[str] = set()
    parsed_any_sheet = False
    now = utc_now()

    try:
        for sheet_name in workbook.sheetnames:
            sheet = workbook[sheet_name]
            rows = list(sheet.iter_rows(values_only=True))
            if not rows:
                continue

            header_idx: Optional[int] = None
            name_col: Optional[int] = None
            shop_no_col: Optional[int] = None
            sno_col: Optional[int] = None
            sales_col: Optional[int] = None
            month_col: Optional[int] = None
            profile_cols: dict[str, int] = {}
            custom_cols: dict[str, int] = {}
            sheet_mappings: list[str] = []

            for idx, row in enumerate(rows[:10]):
                compact_headers = [normalize_compact_header(c) for c in row]
                raw_headers = [safe_str(c) or f"Column_{i + 1}" for i, c in enumerate(row)]

                # Stage A: Flexible Header Matching
                cand_name = next((i for i, h in enumerate(compact_headers) if h in _EXTRA_SHOP_NAME_HEADERS), None)
                cand_no = next((i for i, h in enumerate(compact_headers) if h in _EXTRA_SHOP_NO_HEADERS), None)
                cand_sno = next((i for i, h in enumerate(compact_headers) if h in _EXTRA_SNO_HEADERS), None)
                cand_sales = next((i for i, h in enumerate(compact_headers) if h in _EXTRA_SALES_HEADERS), None)
                cand_month = next((i for i, h in enumerate(compact_headers) if h in _EXTRA_MONTH_HEADERS), None)
                cand_profile: dict[str, int] = {}
                mapped_cols = {
                    i
                    for i in (cand_name, cand_no, cand_sno, cand_sales, cand_month)
                    if i is not None
                }
                cand_mappings: list[str] = []

                for c_idx, h in enumerate(compact_headers):
                    if c_idx in mapped_cols:
                        continue
                    mapped = _EXTRA_COMPACT_PROFILE_HEADER_MAP.get(h)
                    if mapped and mapped not in cand_profile:
                        cand_profile[mapped] = c_idx
                        mapped_cols.add(c_idx)
                        cand_mappings.append(f"{raw_headers[c_idx]} -> {mapped}")

                # Stage B: Content-Pattern Detection on remaining unmapped columns
                cand_custom: dict[str, int] = {}
                data_sample_rows = rows[idx + 1 : idx + 51]
                for c_idx, h in enumerate(compact_headers):
                    if c_idx in mapped_cols:
                        continue
                    col_samples = [
                        r[c_idx] for r in data_sample_rows if c_idx < len(r)
                    ]
                    if not any(format_excel_cell_str(v) is not None for v in col_samples):
                        continue

                    detected_type = _classify_column_by_content(
                        col_samples, known_shop_names
                    )
                    if detected_type == "shop_numbers" and cand_no is None:
                        cand_no = c_idx
                        mapped_cols.add(c_idx)
                        cand_mappings.append(f"{raw_headers[c_idx]} -> shop_numbers (auto)")
                    elif detected_type == "shop_name" and cand_name is None:
                        cand_name = c_idx
                        mapped_cols.add(c_idx)
                        cand_mappings.append(f"{raw_headers[c_idx]} -> shop_name (auto)")
                    elif (
                        detected_type in {"email_id", "contact_number", "gst_number"}
                        and detected_type not in cand_profile
                    ):
                        cand_profile[detected_type] = c_idx
                        mapped_cols.add(c_idx)
                        cand_mappings.append(f"{raw_headers[c_idx]} -> {detected_type} (auto)")
                    elif safe_str(row[c_idx]) is not None:
                        cand_custom[raw_headers[c_idx]] = c_idx

                has_identifier = (
                    cand_name is not None or cand_no is not None or cand_sno is not None
                )
                has_payload = (
                    cand_sales is not None or bool(cand_profile) or bool(cand_custom)
                )
                if has_identifier and has_payload:
                    header_idx = idx
                    name_col = cand_name
                    shop_no_col = cand_no
                    sno_col = cand_sno
                    sales_col = cand_sales
                    month_col = cand_month
                    profile_cols = cand_profile
                    custom_cols = cand_custom
                    sheet_mappings = cand_mappings
                    break

            if header_idx is None:
                continue

            parsed_any_sheet = True
            for m_str in sheet_mappings:
                if m_str not in detected_mappings:
                    detected_mappings.append(m_str)

            sheet_detected_month = (
                resolved_explicit_month
                or normalize_billing_month(sheet_name, default_year=date.today().year)
                or _detect_month_from_sheet_cells(rows[:header_idx])
                or fallback_month
            )

            for row_offset, row in enumerate(rows[header_idx + 1 :], start=header_idx + 2):
                raw_name = format_excel_cell_str(row[name_col]) if name_col is not None and name_col < len(row) else None
                raw_shop_no = format_excel_cell_str(row[shop_no_col]) if shop_no_col is not None and shop_no_col < len(row) else None
                raw_sno = safe_int(row[sno_col]) if sno_col is not None and sno_col < len(row) else None

                if raw_name is None and raw_shop_no is None and raw_sno is None:
                    continue
                if raw_name and normalize_shop_name(raw_name) == "total":
                    continue

                dummy_warnings: list[str] = []
                matched_shop = matcher.match(
                    raw_name=raw_name,
                    raw_shop_no=raw_shop_no,
                    raw_sno=raw_sno,
                    sheet_name=sheet_name,
                    warnings=dummy_warnings,
                    prefer_shop_number=True,
                )
                if matched_shop is None:
                    ident = raw_shop_no or raw_name or f"SNO {raw_sno}"
                    unmatched_shops.append(
                        f"Sheet '{sheet_name}' row {row_offset}: '{ident}' could not be matched to any existing shop."
                    )
                    continue

                sid = matched_shop["id"]

                # 1. Non-destructive shop profile merge (never overwrite existing non-empty fields)
                shop_updates: dict[str, Any] = {}
                for field_name, c_idx in profile_cols.items():
                    if c_idx >= len(row):
                        continue
                    incoming_val = format_excel_cell_str(row[c_idx])
                    if incoming_val is not None and field_name == "gst_number":
                        incoming_val = incoming_val.upper()
                    existing_val = safe_str(matched_shop.get(field_name))
                    if incoming_val is not None and existing_val is None:
                        shop_updates[field_name] = incoming_val
                        matched_shop[field_name] = incoming_val

                # Store truly unclassified columns in custom_fields non-destructively
                existing_custom = dict(matched_shop.get("custom_fields") or {})
                custom_updated_keys: list[str] = []
                for custom_key, c_idx in custom_cols.items():
                    if c_idx >= len(row):
                        continue
                    incoming_val = format_excel_cell_str(row[c_idx])
                    if incoming_val is not None and safe_str(existing_custom.get(custom_key)) is None:
                        existing_custom[custom_key] = incoming_val
                        custom_updated_keys.append(custom_key)

                if shop_updates or custom_updated_keys:
                    shop_oid = parse_object_id(sid)
                    newly_updated_fields = sorted(
                        list(shop_updates.keys()) + custom_updated_keys
                    )
                    update_doc: dict[str, Any] = {
                        **shop_updates,
                        "last_updated_fields": newly_updated_fields,
                        "last_updated_at": now,
                        "updated_at": now,
                    }
                    if custom_updated_keys:
                        update_doc["custom_fields"] = existing_custom
                        matched_shop["custom_fields"] = existing_custom
                    db[SHOPS_COLLECTION].update_one(
                        {"_id": shop_oid},
                        {"$set": update_doc},
                    )
                    updated_shop_ids.add(sid)
                    updated_fields_str = ", ".join(newly_updated_fields)
                    updated_details.append(
                        f"{matched_shop['shop_name']}: filled missing {updated_fields_str}"
                    )

                # 2. Monthly sales merge & bill recalculation
                if sales_col is not None and sales_col < len(row):
                    sales_val = safe_optional_float(row[sales_col])
                    if sales_val is not None:
                        row_month = sheet_detected_month
                        if month_col is not None and month_col < len(row):
                            parsed_m = normalize_billing_month(row[month_col])
                            if parsed_m:
                                row_month = parsed_m
                        detected_months.add(row_month)

                        sales_clean = round(max(0.0, sales_val), 2)
                        existing_bill = db[MONTHLY_BILLS_COLLECTION].find_one(
                            {"shop_id": sid, "billing_month": row_month}
                        )
                        eb_doc = db[EB_READINGS_COLLECTION].find_one(
                            {"shop_id": sid, "billing_month": row_month}
                        )

                        fixed_rs = float(matched_shop.get("fixed_rs_licensing_fee", 0.0))
                        rev_pct = float(matched_shop.get("revenue_share_percent", 0.0))

                        if existing_bill is not None:
                            gst_fee = float(existing_bill.get("gst_licensing_fee", 0.0))
                            maint_val = existing_bill.get("maintenance")
                            eb_charges = float(existing_bill.get("eb_charges", 0.0))
                            if eb_charges == 0.0 and eb_doc is not None:
                                eb_charges = float(eb_doc.get("total_eb_charges", 0.0))
                            prev_out = float(existing_bill.get("previous_outstandings", 0.0))
                            eb_paid = float(existing_bill.get("eb_paid_online", 0.0))
                            acc_paid = float(existing_bill.get("paid_acc_and_cash", 0.0))
                            gst_paid = float(existing_bill.get("paid_gst", 0.0))
                        else:
                            gst_fee = float(matched_shop.get("default_gst_licensing_fee", 0.0))
                            maint_val = matched_shop.get("default_maintenance")
                            eb_charges = (
                                float(eb_doc.get("total_eb_charges", 0.0))
                                if eb_doc is not None
                                else 0.0
                            )
                            prev_out = _get_prior_outstanding_balance(db, sid, row_month)
                            eb_paid = 0.0
                            acc_paid = 0.0
                            gst_paid = 0.0

                        prelim = calculate_monthly_bill_fields(
                            shop_name=matched_shop["shop_name"],
                            billing_month=row_month,
                            monthly_sales=sales_clean,
                            fixed_rs_licensing_fee=fixed_rs,
                            revenue_share_percent=rev_pct,
                            gst_licensing_fee=gst_fee,
                            maintenance=maint_val,
                            eb_charges=eb_charges,
                            previous_outstandings=prev_out,
                        )
                        clamped_eb, clamped_acc, clamped_gst = _clamp_payments_to_charges(
                            eb_paid_online=eb_paid,
                            paid_acc_and_cash=acc_paid,
                            paid_gst=gst_paid,
                            eb_charges=prelim["eb_charges"],
                            monthly_total=prelim["monthly_total"],
                            gst_licensing_fee=prelim["gst_licensing_fee"],
                        )
                        calculated = calculate_monthly_bill_fields(
                            shop_name=matched_shop["shop_name"],
                            billing_month=row_month,
                            monthly_sales=sales_clean,
                            fixed_rs_licensing_fee=fixed_rs,
                            revenue_share_percent=rev_pct,
                            gst_licensing_fee=gst_fee,
                            maintenance=maint_val,
                            eb_charges=eb_charges,
                            previous_outstandings=prev_out,
                            eb_paid_online=clamped_eb,
                            paid_acc_and_cash=clamped_acc,
                            paid_gst=clamped_gst,
                        )
                        bill_fields = {
                            "sno": matched_shop.get("sno"),
                            "shop_id": sid,
                            "shop_name": matched_shop["shop_name"],
                            "shop_numbers": matched_shop.get("shop_numbers", []),
                            "billing_month": row_month,
                            **calculated,
                            "updated_at": now,
                        }

                        if existing_bill is not None:
                            db[MONTHLY_BILLS_COLLECTION].update_one(
                                {"_id": existing_bill["_id"]},
                                {"$set": bill_fields},
                            )
                            saved_bill = db[MONTHLY_BILLS_COLLECTION].find_one(
                                {"_id": existing_bill["_id"]}
                            )
                            if saved_bill is not None:
                                record_bill_revision(
                                    db, saved_bill, seed_if_missing=existing_bill
                                )
                        else:
                            bill_fields["created_at"] = now
                            res = db[MONTHLY_BILLS_COLLECTION].insert_one(bill_fields)
                            saved_bill = db[MONTHLY_BILLS_COLLECTION].find_one(
                                {"_id": res.inserted_id}
                            )
                            if saved_bill is not None:
                                record_bill_revision(db, saved_bill)

                        sales_bills_updated += 1
                        updated_details.append(
                            f"{matched_shop['shop_name']} ({row_month}): "
                            f"monthly_sales=₹{sales_clean:,.2f}, "
                            f"rs_licensing_fee=₹{calculated['rs_licensing_fee']:,.2f}, "
                            f"monthly_total=₹{calculated['monthly_total']:,.2f}"
                        )
                        if (
                            calculated["maintenance_missing_alert"]
                            and calculated["alert_message"]
                        ):
                            alerts.append(calculated["alert_message"])

        if not parsed_any_sheet:
            raise ExcelParsingError(
                "Could not locate valid shop identifier and detail/sales columns in the uploaded Excel file."
            )
    finally:
        if workbook is not None:
            workbook.close()

    sorted_months = sorted(detected_months)
    summary_month = ", ".join(sorted_months) if sorted_months else fallback_month

    return {
        "status": "success",
        "billing_month": summary_month,
        "detected_months": sorted_months if sorted_months else [fallback_month],
        "shops_updated": len(updated_shop_ids),
        "sales_bills_updated": sales_bills_updated,
        "detected_mappings": detected_mappings,
        "updated_details": updated_details,
        "unmatched_shops": unmatched_shops,
        "alerts": alerts,
    }

