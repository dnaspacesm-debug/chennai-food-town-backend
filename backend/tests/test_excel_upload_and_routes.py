from datetime import date, datetime, timedelta
from io import BytesIO
from unittest.mock import MagicMock, patch

import openpyxl
import pytest
from pymongo.errors import OperationFailure

from app.models.bill_model import ensure_bill_indexes
from app.models.eb_model import ensure_eb_indexes
from app.models.shop_model import ensure_shop_indexes


def _build_sample_workbook_bytes() -> bytes:
    wb = openpyxl.Workbook()

    # Sheet 1: Profile
    profile = wb.active
    profile.title = "Profile"
    profile.append(
        [
            "SNo",
            "Agreement Date",
            "Agreement (Status)",
            "Shop Number",
            "Shop name",
            "GST Number",
            "Name",
            "ID",
            "Address",
            "Contact Number",
            "Email ID",
            "Shop Name and Menu Highlights",
            "Shop size",
            "Adv",
            "Rent / Licensing fee",
            "Maintenance",
            "Revenue Share",
            "GST",
        ]
    )
    recent_date = date(2026, 1, 20)
    old_date = date(2024, 1, 1)

    profile.append(
        [
            1,
            recent_date,
            "Active",
            "Shop 1",
            "Oh my Bakes",
            "33ABCDE1234F1Z5",
            "Arun",
            "PAN123",
            "Chennai",
            "9876543210",
            "arun@example.com",
            "Bakery & Cakes",
            "200 sqft",
            50000,
            20000,
            None,  # Missing maintenance -> should trigger alert
            0.12,
            10000,
        ]
    )
    profile.append(
        [
            2,
            old_date,
            "Vacated",
            "shop2'3",
            "Tea Junction",
            None,
            "Priya",
            "AADHAR456",
            "Chennai",
            "9876500000",
            "priya@example.com",
            "Tea & Snacks",
            "300 sqft",
            40000,
            25000,
            3000,
            "10%",
            12000,
        ]
    )
    # Non-shop reference/sample rows below Profile table (must be ignored)
    profile.append([None, None, None, None, "Minimum Business", None, None, None, None, None, None, None, None, None, 15000])
    profile.append(["Note", None, None, None, "Bloombay Enterprises Pvt Ltd"])

    # Sheet 2: EB (stacked sections)
    eb = wb.create_sheet("EB")
    jan_dt = datetime(2026, 1, 1)
    # Section 1: Manual Entry
    eb.append(["SNO", "Shop for", jan_dt, "Manual Entry"])
    eb.append([1, "Oh my Cakes", None, None])  # Cross-sheet name variant
    eb.append([1.1, "Main Meter Reading - 1", 120, None])
    eb.append([1.2, "Main Meter Reading - 2", 80, None])
    eb.append([2, "Tea Junction", None, None])
    eb.append([2.1, "Main Meter Reading - 1", 50, None])
    eb.append([])
    # Section 2: No of Units
    eb.append(["SNO", "Shop for", jan_dt, "No of Units"])
    eb.append([1.1, "Main Meter Reading - 1", 100, None])  # Implies prev=20
    eb.append([1.2, "Main Meter Reading - 2", 50, None])   # Implies prev=30
    eb.append([2.1, "Main Meter Reading - 1", 50, None])
    eb.append([])
    # Section 3: Price
    eb.append(["SNO", "Shop for", jan_dt, "Price"])
    eb.append([1.1, "Main Meter Reading - 1", 14.5, None])
    eb.append([1.2, "Main Meter Reading - 2", 14.5, None])
    eb.append([2.1, "Main Meter Reading - 1", 15.0, None])

    # Sheet 3: Jan-Calculation
    calc = wb.create_sheet("Jan-Calculation")
    calc.append(
        [
            "SNO",
            "TPK Shop No",
            "Shop for",
            "GST Licensing Fee",
            "GST(18%)",
            "MG & Licensing Fee",
            "Cash",
            "Maintenance",
            "EB Charges",
            "Monthly Total",
            "Previous Outstandings(if Any)",
            "EB Paid(Online)",
            "Paid (Acc & Cash)",
            "Paid (GST)",
            "Total Balance",
        ]
    )
    calc.append(
        [
            1,
            "Shop 1",
            "Cake Store",  # Another cross-sheet name variant for Shop 1
            10000,
            1800,
            20021,
            10021,
            None,  # Missing maintenance -> alert
            2175,
            34021,
            0,
            0,
            0,
            0,
            34021,
        ]
    )
    calc.append(
        [
            2,
            "Shop 2'3",
            "Tea Junction",
            12000,
            2160,
            25000,
            13000,
            3000,
            750,
            43910,
            1000,
            750,
            13000,
            14160,
            17000,
        ]
    )
    calc.append([None, None, "Total", 22000, 3960, 45021])

    stream = BytesIO()
    wb.save(stream)
    wb.close()
    return stream.getvalue()


def test_excel_upload_with_swagger_string_and_cross_sheet_matching(api_client) -> None:
    xlsx_bytes = _build_sample_workbook_bytes()

    resp = api_client.post(
        "/api/v1/upload/excel",
        files={
            "file": (
                "App for Fc.xlsx",
                xlsx_bytes,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        data={"billing_month": "string"},
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["billing_month"] == "2026-01"
    assert payload["shops_upserted"] == 2
    assert payload["eb_records_upserted"] == 2
    assert payload["bills_upserted"] == 2
    # Cross-sheet warnings for Oh my Cakes & Cake Store
    assert len(payload["warnings"]) >= 2
    assert any("Oh my Cakes" in w for w in payload["warnings"])
    assert any("Cake Store" in w for w in payload["warnings"])
    # Missing maintenance popup alert for Oh my Bakes
    assert len(payload["alerts"]) == 1
    assert "Oh my Bakes" in payload["alerts"][0]

    # Verify shops list & status filtering
    all_shops = api_client.get("/api/v1/shops").json()
    assert len(all_shops) == 2
    bakes = next(s for s in all_shops if s["shop_name"] == "Oh my Bakes")
    assert bakes["agreement_status"] == "Active"
    assert bakes["revenue_share_percent"] == 12.0
    assert set(bakes["aliases"]) == {"Oh my Cakes", "Cake Store"}

    vacated_shops = api_client.get("/api/v1/shops", params={"status": "Vacated"}).json()
    assert len(vacated_shops) == 1
    assert vacated_shops[0]["shop_name"] == "Tea Junction"
    assert vacated_shops[0]["shop_numbers"] == ["Shop 2", "Shop 3"]

    # Verify EB readings synced to bills (100+50 units * 14.5 = 2175.0)
    bills = api_client.get("/api/v1/bills", params={"billing_month": "2026-01"}).json()
    assert len(bills) == 2
    bakes_bill = next(b for b in bills if b["shop_name"] == "Oh my Bakes")
    assert bakes_bill["eb_charges"] == 2175.0
    assert bakes_bill["rs_licensing_fee"] == 20021.0
    assert bakes_bill["cash_amount"] == 10021.0
    assert bakes_bill["maintenance_missing_alert"] is True


def test_shop_crud_endpoints(api_client) -> None:
    create_resp = api_client.post(
        "/api/v1/shops",
        json={
            "sno": 10,
            "shop_name": "Waffle House",
            "shop_numbers_raw": "Shop 10",
            "agreement_date": date.today().isoformat(),
            "fixed_rs_licensing_fee": 18000.0,
            "revenue_share_percent": 10.0,
            "default_gst_licensing_fee": 9000.0,
            "default_maintenance": 1500.0,
        },
    )
    assert create_resp.status_code == 201
    created = create_resp.json()
    shop_id = created["id"]
    assert created["agreement_status"] == "Active"

    get_resp = api_client.get(f"/api/v1/shops/{shop_id}")
    assert get_resp.status_code == 200
    assert get_resp.json()["shop_name"] == "Waffle House"

    patch_resp = api_client.patch(
        f"/api/v1/shops/{shop_id}",
        json={"default_maintenance": 2000.0},
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["default_maintenance"] == 2000.0

    del_resp = api_client.delete(f"/api/v1/shops/{shop_id}")
    assert del_resp.status_code == 200
    assert api_client.get(f"/api/v1/shops/{shop_id}").status_code == 404


def test_upload_rejects_non_xlsx_file(api_client) -> None:
    resp = api_client.post(
        "/api/v1/upload/excel",
        files={"file": ("notes.txt", b"not an excel file", "text/plain")},
        data={"billing_month": "string"},
    )
    assert resp.status_code == 400
    assert "Invalid file format" in resp.json()["detail"]


def test_upload_unexpected_error_returns_json_detail(api_client) -> None:
    with patch(
        "app.routes.upload_routes.parse_and_import_excel",
        side_effect=RuntimeError("unexpected parser crash"),
    ):
        resp = api_client.post(
            "/api/v1/upload/excel",
            files={
                "file": (
                    "App for Fc.xlsx",
                    b"dummy",
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
    assert resp.status_code == 500
    assert resp.json() == {"detail": "unexpected parser crash"}


def test_ensure_indexes_skips_custom_named_and_handles_conflict_codes() -> None:
    shops_col = MagicMock()
    shops_col.index_information.return_value = {
        "_id_": {"v": 2, "key": [("_id", 1)]},
        "uq_shops_shop_name": {"v": 2, "key": [("shop_name", 1)], "unique": True},
        "idx_shops_aliases": {"v": 2, "key": [("aliases", 1)]},
        "idx_shops_sno": {"v": 2, "key": [("sno", 1)]},
    }
    eb_col = MagicMock()
    eb_col.index_information.return_value = {}
    eb_col.create_index.side_effect = OperationFailure(
        "Index already exists with a different name", code=85
    )
    bills_col = MagicMock()
    bills_col.index_information.return_value = {}
    bills_col.create_index.side_effect = OperationFailure(
        "IndexKeySpecsConflict", code=86
    )

    mock_db = {
        "shops": shops_col,
        "eb_readings": eb_col,
        "monthly_bills": bills_col,
    }

    ensure_shop_indexes(mock_db)  # type: ignore[arg-type]
    shops_col.create_index.assert_not_called()

    ensure_eb_indexes(mock_db)  # type: ignore[arg-type]
    ensure_bill_indexes(mock_db)  # type: ignore[arg-type]

    # Non-conflict OperationFailure codes must still propagate
    eb_col.create_index.side_effect = OperationFailure("Unauthorized", code=13)
    with pytest.raises(OperationFailure):
        ensure_eb_indexes(mock_db)  # type: ignore[arg-type]


def test_eb_main_row_fallback_when_sub_rows_blank(api_client) -> None:
    wb = openpyxl.Workbook()
    profile = wb.active
    profile.title = "Profile"
    profile.append(
        [
            "SNo",
            "Agreement Date",
            "Agreement (Status)",
            "Shop Number",
            "Shop name",
            "Rent / Licensing fee",
            "Maintenance",
            "Revenue Share",
            "GST",
        ]
    )
    profile.append(
        [1, date(2025, 12, 1), "Active", "Shop 1", "Oh my Bakes", 20000, 2000, 0.10, 10000]
    )

    eb = wb.create_sheet("EB")
    dec_dt = datetime(2025, 12, 1)
    jan_dt = datetime(2026, 1, 1)
    # Main shop row has cumulative readings 102 and 153; sub-meter rows 1.1 and 1.2 are blank
    eb.append(["SNO", "Shop for", dec_dt, jan_dt, "Manual Entry"])
    eb.append([1, "Oh my Cakes", 102, 153, None])
    eb.append([1.1, "Main Meter Reading - 1", None, None, None])
    eb.append([1.2, "Main Meter Reading - 2", None, None, None])
    eb.append([])
    eb.append(["SNO", "Shop for", dec_dt, jan_dt, "No of Units"])
    eb.append([1, "Oh my Cakes", 0, 51, None])
    eb.append([])
    eb.append(["SNO", "Shop for", dec_dt, jan_dt, "Price"])
    eb.append([1, "Oh my Cakes", 14.5, 14.5, None])

    calc = wb.create_sheet("Jan-Calculation")
    calc.append(
        [
            "SNO",
            "TPK Shop No",
            "Shop for",
            "GST Licensing Fee",
            "MG & Licensing Fee",
            "Maintenance",
            "EB Charges",
        ]
    )
    calc.append([1, "Shop 1", "Oh my Bakes", 10000, 20000, 2000, 0])

    stream = BytesIO()
    wb.save(stream)
    wb.close()

    resp = api_client.post(
        "/api/v1/upload/excel",
        files={
            "file": (
                "App for Fc.xlsx",
                stream.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        data={"billing_month": "string"},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["eb_records_upserted"] == 2
    assert data["bills_upserted"] == 1

    shops = api_client.get("/api/v1/shops").json()
    shop_id = shops[0]["id"]
    eb_records = api_client.get(f"/api/v1/eb/{shop_id}").json()
    assert len(eb_records) == 2

    dec_rec = next(r for r in eb_records if r["billing_month"] == "2025-12")
    assert dec_rec["meters"][0]["meter_id"] == "main_1"
    assert dec_rec["meters"][0]["previous_reading"] == 0.0
    assert dec_rec["meters"][0]["current_reading"] == 102.0
    assert dec_rec["total_units"] == 102.0
    assert dec_rec["total_eb_charges"] == 1479.0

    jan_rec = next(r for r in eb_records if r["billing_month"] == "2026-01")
    assert jan_rec["meters"][0]["previous_reading"] == 102.0
    assert jan_rec["meters"][0]["current_reading"] == 153.0
    assert jan_rec["total_units"] == 51.0
    assert jan_rec["total_eb_charges"] == 739.5

    bills = api_client.get("/api/v1/bills", params={"billing_month": "2026-01"}).json()
    assert bills[0]["eb_charges"] == 739.5


def test_frontend_dashboard_served_at_app_and_root_preserved(api_client) -> None:
    root_redirect = api_client.get("/", follow_redirects=False)
    assert root_redirect.status_code == 307
    assert root_redirect.headers["location"] == "/app/"

    root_resp = api_client.get("/")
    assert root_resp.status_code == 200
    assert "Chennai Food Town" in root_resp.text

    app_resp = api_client.get("/app/")
    assert app_resp.status_code == 200
    assert "Property Management &amp; Billing System" in app_resp.text
    assert "shops-card-grid" in app_resp.text
    assert "upload-history-list" in app_resp.text
    assert "report-filter-form" in app_resp.text
    assert "overview-pie-canvas" in app_resp.text
    assert "billing-cards-grid" in app_resp.text
    assert "shop-billing-dashboard" in app_resp.text
    assert "btn-sdb-undo" in app_resp.text
    assert "btn-sdb-redo" in app_resp.text
    assert "excel-upload-form" in app_resp.text
    assert "extra-upload-form" in app_resp.text


def test_extra_excel_upload_merges_missing_shop_details_and_monthly_sales(api_client) -> None:
    # Create Shop 1 with existing owner & contact, but missing email_id and address
    shop_resp = api_client.post(
        "/api/v1/shops",
        json={
            "sno": 1,
            "shop_name": "Oh my Bakes",
            "shop_numbers_raw": "Shop 1",
            "agreement_date": "2026-01-01",
            "owner_name": "Arun",
            "contact_number": "9876543210",
            "email_id": None,
            "address": None,
            "fixed_rs_licensing_fee": 20000.0,
            "revenue_share_percent": 10.0,
            "default_gst_licensing_fee": 10000.0,
            "default_maintenance": 2000.0,
        },
    )
    assert shop_resp.status_code == 201
    shop_id = shop_resp.json()["id"]

    # 1. Extra profile sheet: Shop 1 + Email + Owner (existing owner "Arun" must NOT be overwritten)
    wb_profile = openpyxl.Workbook()
    ws_p = wb_profile.active
    ws_p.title = "Extra Details"
    ws_p.append(["Shop No", "Email", "Owner Name", "Address"])
    ws_p.append(["Shop 1", "bakes@example.com", "Should Not Overwrite", "Food Court Stall 1"])
    ws_p.append(["Shop 99", "unknown@example.com", "Ghost", "Nowhere"])
    stream_p = BytesIO()
    wb_profile.save(stream_p)
    wb_profile.close()

    resp_p = api_client.post(
        "/api/v1/upload/excel-extra",
        files={
            "file": (
                "extra_contacts.xlsx",
                stream_p.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        data={"billing_month": "2026-01"},
    )
    assert resp_p.status_code == 200
    data_p = resp_p.json()
    assert data_p["shops_updated"] == 1
    assert data_p["sales_bills_updated"] == 0
    assert len(data_p["unmatched_shops"]) == 1
    assert "Shop 99" in data_p["unmatched_shops"][0]

    refreshed_shop = api_client.get(f"/api/v1/shops/{shop_id}").json()
    assert refreshed_shop["email_id"] == "bakes@example.com"
    assert refreshed_shop["address"] == "Food Court Stall 1"
    # Existing non-empty fields preserved
    assert refreshed_shop["owner_name"] == "Arun"
    assert refreshed_shop["contact_number"] == "9876543210"

    # 2. Extra Monthly Sales sheet: Shop 1 + Monthly Sales = 500,000 -> RS = max(20000, 50000) = 50000
    wb_sales = openpyxl.Workbook()
    ws_s = wb_sales.active
    ws_s.title = "Jan Sales"
    ws_s.append(["Shop Number", "Monthly Sales"])
    ws_s.append(["shop 1", 500000])
    stream_s = BytesIO()
    wb_sales.save(stream_s)
    wb_sales.close()

    resp_s = api_client.post(
        "/api/v1/upload/excel-extra",
        files={
            "file": (
                "jan_sales.xlsx",
                stream_s.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        data={"billing_month": "2026-01"},
    )
    assert resp_s.status_code == 200
    data_s = resp_s.json()
    assert data_s["sales_bills_updated"] == 1
    assert len(data_s["updated_details"]) == 1

    bills = api_client.get(
        "/api/v1/bills",
        params={"billing_month": "2026-01", "shop_id": shop_id},
    ).json()
    assert len(bills) == 1
    bill = bills[0]
    assert bill["monthly_sales"] == 500000.0
    assert bill["revenue_share_amount"] == 50000.0
    assert bill["rs_licensing_fee"] == 50000.0
    # gst18=1800, rs=50000, cash=40000, maint=2000, eb=0 -> 93800
    assert bill["monthly_total"] == 93800.0


def test_upload_history_persists_and_increments(api_client) -> None:
    empty_hist = api_client.get("/api/v1/upload/history")
    assert empty_hist.status_code == 200
    assert empty_hist.json() == {"total_uploads": 0, "uploads": []}

    xlsx_bytes = _build_sample_workbook_bytes()
    first = api_client.post(
        "/api/v1/upload/excel",
        files={
            "file": (
                "Jan_Fc.xlsx",
                xlsx_bytes,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        data={"billing_month": "string"},
    )
    assert first.status_code == 200
    assert first.json()["total_uploads"] == 1

    second = api_client.post(
        "/api/v1/upload/excel",
        files={
            "file": (
                "Feb_Fc.xlsx",
                xlsx_bytes,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        data={"billing_month": "2026-02"},
    )
    assert second.status_code == 200
    assert second.json()["total_uploads"] == 2

    hist_resp = api_client.get("/api/v1/upload/history")
    assert hist_resp.status_code == 200
    hist = hist_resp.json()
    assert hist["total_uploads"] == 2
    assert len(hist["uploads"]) == 2
    assert hist["uploads"][0]["filename"] == "Feb_Fc.xlsx"
    assert hist["uploads"][0]["billing_month"] == "2026-02"
    assert hist["uploads"][1]["filename"] == "Jan_Fc.xlsx"
    assert hist["uploads"][1]["billing_month"] == "2026-01"

    css_resp = api_client.get("/app/styles.css")
    assert css_resp.status_code == 200

    js_resp = api_client.get("/app/app.js")
    assert js_resp.status_code == 200


def test_simplified_eb_sheet_banner_row_and_agreement_start_guard(api_client) -> None:
    wb = openpyxl.Workbook()
    profile = wb.active
    profile.title = "Profile"
    profile.append(
        [
            "SNo",
            "Agreement Date",
            "Agreement (Status)",
            "Shop Number",
            "Shop name",
            "Rent / Licensing fee",
            "Maintenance",
            "Revenue Share",
            "GST",
        ]
    )
    profile.append(
        [1, date(2025, 4, 1), "Active", "Shop 1", "Oh my Bakes", 20000, 2000, 0.10, 10000]
    )
    profile.append(
        [2, date(2025, 6, 1), "Active", "Shop 2", "Dosa Hub", 18000, 1500, 0.10, 9000]
    )

    eb = wb.create_sheet("EB")
    # Row 1: decorative yellow banner row
    eb.append(["FOOD COURT ELECTRICITY METER READINGS (FY 2025-26)"])
    # Row 2: header row with <MonthName>-<YY> labels, no No of Units / Price sections
    eb.append(
        [
            "SNO",
            "Shop for",
            "April-25",
            "May-25",
            "June-25",
            "July-25",
            "January-26",
            "February-26",
            "March-26",
        ]
    )
    eb.append([1, "Oh my Cakes", 100, 150, 200, 250, 550, 600, 650])
    eb.append([1.1, "Main Meter Reading - 1", None, None, None, None, None, None, None])
    eb.append([1.2, "Main Meter Reading - 2", None, None, None, None, None, None, None])
    # Shop 2 has pre-agreement values in April/May that must be ignored until June-25
    eb.append([2, "Dosa Hub", 50, 75, 120, 180, 300, 340, 400])

    calc = wb.create_sheet("Jan-Calculation")
    calc.append(
        [
            "SNO",
            "TPK Shop No",
            "Shop for",
            "GST Licensing Fee",
            "MG & Licensing Fee",
            "Maintenance",
            "EB Charges",
        ]
    )
    calc.append([1, "Shop 1", "Oh my Bakes", 10000, 20000, 2000, 0])
    calc.append([2, "Shop 2", "Dosa Hub", 9000, 18000, 1500, 0])

    stream = BytesIO()
    wb.save(stream)
    wb.close()

    resp = api_client.post(
        "/api/v1/upload/excel",
        files={
            "file": (
                "App for Fc.xlsx",
                stream.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        data={"billing_month": "string"},
    )
    assert resp.status_code == 200
    data = resp.json()
    # Shop 1: 7 months (2025-04 .. 2026-03); Shop 2: 5 months (2025-06 .. 2026-03) -> 12
    assert data["eb_records_upserted"] == 12

    shops = api_client.get("/api/v1/shops").json()
    shop1 = next(s for s in shops if s["shop_name"] == "Oh my Bakes")
    shop2 = next(s for s in shops if s["shop_name"] == "Dosa Hub")

    eb1 = api_client.get(f"/api/v1/eb/{shop1['id']}").json()
    by_month1 = {r["billing_month"]: r for r in eb1}
    assert by_month1["2025-04"]["total_units"] == 100.0
    assert by_month1["2025-04"]["total_eb_charges"] == 1450.0
    assert by_month1["2025-05"]["total_units"] == 50.0
    assert by_month1["2025-05"]["total_eb_charges"] == 725.0
    assert by_month1["2025-06"]["total_units"] == 50.0
    assert by_month1["2026-03"]["total_units"] == 50.0

    # Shop 2 started 2025-06-01: pre-agreement 2025-04/05 skipped, 2025-06 starts from prev=0 -> 120 units
    eb2 = api_client.get(f"/api/v1/eb/{shop2['id']}").json()
    by_month2 = {r["billing_month"]: r for r in eb2}
    assert "2025-04" not in by_month2
    assert "2025-05" not in by_month2
    assert by_month2["2025-06"]["meters"][0]["previous_reading"] == 0.0
    assert by_month2["2025-06"]["total_units"] == 120.0
    assert by_month2["2025-06"]["total_eb_charges"] == 1740.0
    assert by_month2["2025-07"]["meters"][0]["previous_reading"] == 120.0
    assert by_month2["2025-07"]["total_units"] == 60.0


def test_bulk_delete_shops_cascades_eb_bills_and_revisions(api_client, fake_db) -> None:
    xlsx_bytes = _build_sample_workbook_bytes()
    upload_resp = api_client.post(
        "/api/v1/upload/excel",
        files={
            "file": (
                "App for Fc.xlsx",
                xlsx_bytes,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
        data={"billing_month": "2026-01"},
    )
    assert upload_resp.status_code == 200

    # Add a third shop so we delete 2 and keep 1 active in Shops Master
    shop3 = api_client.post(
        "/api/v1/shops",
        json={
            "sno": 3,
            "shop_name": "Chai Point",
            "shop_numbers_raw": "Shop 4",
            "agreement_date": "2026-01-01",
            "fixed_rs_licensing_fee": 12000.0,
            "default_gst_licensing_fee": 6000.0,
            "default_maintenance": 1000.0,
        },
    )
    assert shop3.status_code == 201
    shop3_id = shop3.json()["id"]

    # Create EB reading + bill + revision for Shop 3
    eb3 = api_client.post(
        f"/api/v1/eb/{shop3_id}/readings",
        json={
            "billing_month": "2026-01",
            "meters": [
                {
                    "meter_name": "Main Meter Reading - 1",
                    "meter_type": "main",
                    "previous_reading": 0,
                    "current_reading": 20,
                    "unit_rate": 14.5,
                }
            ],
        },
    )
    assert eb3.status_code == 200
    bill3 = api_client.post(
        "/api/v1/bills/generate",
        json={"billing_month": "2026-01", "shop_id": shop3_id},
    )
    assert bill3.status_code == 200
    bill3_id = bill3.json()["bills"][0]["id"]
    api_client.patch(f"/api/v1/bills/{bill3_id}", json={"maintenance": 1200.0})

    shops = api_client.get("/api/v1/shops").json()
    assert len(shops) == 3
    bakes = next(s for s in shops if s["shop_name"] == "Oh my Bakes")
    tea = next(s for s in shops if s["shop_name"] == "Tea Junction")

    # Ensure revisions exist for deleted shops too
    bakes_bill = api_client.get(
        "/api/v1/bills", params={"billing_month": "2026-01", "shop_id": bakes["id"]}
    ).json()[0]
    api_client.patch(
        f"/api/v1/bills/{bakes_bill['id']}", json={"maintenance": 3000.0}
    )

    # Also plant an orphaned EB and Bill record to verify master-shop filtering & purge
    fake_db["eb_readings"].insert_one(
        {
            "shop_id": "nonexistent_orphan_shop",
            "shop_name": "Ghost Shop",
            "billing_month": "2026-01",
            "meters": [],
            "total_units": 99.0,
            "unit_rate": 14.5,
            "total_eb_charges": 1435.5,
        }
    )
    fake_db["monthly_bills"].insert_one(
        {
            "shop_id": "nonexistent_orphan_shop",
            "shop_name": "Ghost Shop",
            "shop_numbers": ["Shop 99"],
            "billing_month": "2026-01",
            "monthly_sales": 0.0,
            "fixed_rs_licensing_fee": 1000.0,
            "revenue_share_percent": 0.0,
            "revenue_share_amount": 0.0,
            "rs_licensing_fee": 1000.0,
            "gst_licensing_fee": 500.0,
            "gst_18_percent": 90.0,
            "cash_amount": 500.0,
            "maintenance": 100.0,
            "maintenance_missing_alert": False,
            "eb_charges": 0.0,
            "monthly_total": 1690.0,
            "previous_outstandings": 0.0,
            "eb_paid_online": 0.0,
            "paid_acc_and_cash": 0.0,
            "paid_gst": 0.0,
            "total_balance": 1690.0,
        }
    )

    # Bulk delete Oh my Bakes and Tea Junction
    del_resp = api_client.post(
        "/api/v1/shops/bulk-delete",
        json={"shop_ids": [bakes["id"], tea["id"]]},
    )
    assert del_resp.status_code == 200
    del_data = del_resp.json()
    assert del_data["status"] == "deleted"
    assert del_data["deleted_shops"] == 2
    assert del_data["deleted_eb_records"] >= 2
    assert del_data["deleted_bills"] == 2
    assert del_data["deleted_revisions"] >= 1

    # Remaining Shops Master shop should be ONLY Chai Point
    remaining_shops = api_client.get("/api/v1/shops").json()
    assert [s["shop_name"] for s in remaining_shops] == ["Chai Point"]

    # EB & Monthly Billing must only reflect Shops Master (Chai Point) + clean up orphans
    eb_all = api_client.get("/api/v1/eb", params={"billing_month": "2026-01"}).json()
    assert [r["shop_id"] for r in eb_all] == [shop3_id]
    assert (
        fake_db["eb_readings"].count_documents({"shop_id": "nonexistent_orphan_shop"})
        == 0
    )

    bills_all = api_client.get(
        "/api/v1/bills", params={"billing_month": "2026-01"}
    ).json()
    assert [b["shop_id"] for b in bills_all] == [shop3_id]
    assert (
        fake_db["monthly_bills"].count_documents(
            {"shop_id": "nonexistent_orphan_shop"}
        )
        == 0
    )
    assert (
        fake_db["bill_revisions"].count_documents(
            {"shop_id": {"$in": [bakes["id"], tea["id"]]}}
        )
        == 0
    )


def test_bulk_delete_handles_string_ids_and_returns_404_when_none_matched(
    api_client, fake_db
) -> None:
    fake_db["shops"].insert_one(
        {
            "_id": "custom_shop_str_id",
            "sno": 9,
            "shop_name": "String ID Stall",
            "shop_numbers_raw": "Shop 9",
            "shop_numbers": ["Shop 9"],
            "agreement_status": "Active",
        }
    )
    fake_db["eb_readings"].insert_one(
        {
            "shop_id": "custom_shop_str_id",
            "shop_name": "String ID Stall",
            "billing_month": "2026-01",
            "meters": [],
            "total_units": 10.0,
            "unit_rate": 14.5,
            "total_eb_charges": 145.0,
        }
    )
    fake_db["monthly_bills"].insert_one(
        {
            "shop_id": "custom_shop_str_id",
            "shop_name": "String ID Stall",
            "billing_month": "2026-01",
            "monthly_total": 1000.0,
            "total_balance": 1000.0,
        }
    )
    fake_db["bill_revisions"].insert_one(
        {
            "shop_id": "custom_shop_str_id",
            "billing_month": "2026-01",
            "snapshots": [],
            "current_index": 0,
        }
    )

    resp = api_client.post(
        "/api/v1/shops/bulk-delete",
        json={"shop_ids": ["custom_shop_str_id"]},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["deleted_count"] == 1
    assert body["deleted_shops"] == 1
    assert body["deleted_eb"] == 1
    assert body["deleted_bills"] == 1
    assert body["deleted_revisions"] == 1

    missing_resp = api_client.post(
        "/api/v1/shops/bulk-delete",
        json={"shop_ids": ["custom_shop_str_id"]},
    )
    assert missing_resp.status_code == 404


def test_extra_excel_upload_auto_detects_month_without_billing_month_param(
    api_client,
) -> None:
    xlsx_bytes = _build_sample_workbook_bytes()
    upload_resp = api_client.post(
        "/api/v1/upload/excel",
        files={
            "file": (
                "App for Fc.xlsx",
                xlsx_bytes,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert upload_resp.status_code == 200
    assert upload_resp.json()["billing_month"] == "2026-01"

    wb = openpyxl.Workbook()
    # Sheet 1: Month in sheet name ("Feb 2026")
    ws_feb = wb.active
    ws_feb.title = "Feb 2026"
    ws_feb.append(["Shop Number", "Monthly Sales", "Address"])
    ws_feb.append(["Shop 1", 400000, "Stall 1 Updated"])

    # Sheet 2: Title row ("Sales Report - March 2026") + row-level Month override
    ws_multi = wb.create_sheet("Sales Sheet")
    ws_multi.append(["Sales Report - March 2026"])
    ws_multi.append(["Shop Name", "Monthly Sales", "Month"])
    ws_multi.append(["Oh my Bakes", 300000, None])  # inherits March 2026 from title row
    ws_multi.append(["Tea Junction", 350000, "2026-04"])  # explicit row month

    stream = BytesIO()
    wb.save(stream)
    wb.close()

    # Call /excel-extra with NO billing_month form parameter at all
    resp = api_client.post(
        "/api/v1/upload/excel-extra",
        files={
            "file": (
                "extra_sales.xlsx",
                stream.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["sales_bills_updated"] == 3
    assert set(data["detected_months"]) == {"2026-02", "2026-03", "2026-04"}

    shops = api_client.get("/api/v1/shops").json()
    bakes = next(s for s in shops if s["shop_name"] == "Oh my Bakes")
    tea = next(s for s in shops if s["shop_name"] == "Tea Junction")

    feb_bills = api_client.get(
        "/api/v1/bills", params={"billing_month": "2026-02", "shop_id": bakes["id"]}
    ).json()
    assert len(feb_bills) == 1
    assert feb_bills[0]["monthly_sales"] == 400000.0
    assert feb_bills[0]["rs_licensing_fee"] == 48000.0  # 12% of 400,000 > 20,000

    mar_bills = api_client.get(
        "/api/v1/bills", params={"billing_month": "2026-03", "shop_id": bakes["id"]}
    ).json()
    assert len(mar_bills) == 1
    assert mar_bills[0]["monthly_sales"] == 300000.0

    apr_bills = api_client.get(
        "/api/v1/bills", params={"billing_month": "2026-04", "shop_id": tea["id"]}
    ).json()
    assert len(apr_bills) == 1
    assert apr_bills[0]["monthly_sales"] == 350000.0


def test_extra_excel_upload_detects_shop_mail_and_arbitrary_email_column_by_content(
    api_client,
) -> None:
    s1 = api_client.post(
        "/api/v1/shops",
        json={
            "sno": 1,
            "shop_name": "Oh my Cakes",
            "shop_numbers_raw": "Shop 1",
            "agreement_date": "2026-01-01",
            "owner_name": "Arun",
        },
    )
    assert s1.status_code == 201
    s1_id = s1.json()["id"]

    s2 = api_client.post(
        "/api/v1/shops",
        json={
            "sno": 2,
            "shop_name": "Madras Filter Coffee & Tiffin",
            "shop_numbers_raw": "Shop 2",
            "agreement_date": "2026-01-01",
            "owner_name": "Ravi",
        },
    )
    assert s2.status_code == 201
    s2_id = s2.json()["id"]

    # 1. Header 'shop_mail' -> email_id on Shop 1
    wb1 = openpyxl.Workbook()
    ws1 = wb1.active
    ws1.title = "Contacts"
    ws1.append(["Shop", "shop_mail"])
    ws1.append(["Shop 1", "ohmycakes@gmail.com"])
    stream1 = BytesIO()
    wb1.save(stream1)
    wb1.close()

    resp1 = api_client.post(
        "/api/v1/upload/excel-extra",
        files={
            "file": (
                "shop_emails.xlsx",
                stream1.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert resp1.status_code == 200
    data1 = resp1.json()
    assert data1["shops_updated"] == 1
    assert any("shop_mail -> email_id" in m for m in data1["detected_mappings"])

    shop1_updated = api_client.get(f"/api/v1/shops/{s1_id}").json()
    assert shop1_updated["email_id"] == "ohmycakes@gmail.com"
    assert shop1_updated["owner_name"] == "Arun"
    assert "email_id" in shop1_updated["last_updated_fields"]
    assert shop1_updated["last_updated_at"] is not None

    # 2. Completely arbitrary header 'Info_Col' + 'Unit' -> auto-detected by content pattern
    wb2 = openpyxl.Workbook()
    ws2 = wb2.active
    ws2.title = "Sheet1"
    ws2.append(["Unit", "Info_Col"])
    ws2.append(["Shop 2", "madrascoffee@gmail.com"])
    stream2 = BytesIO()
    wb2.save(stream2)
    wb2.close()

    resp2 = api_client.post(
        "/api/v1/upload/excel-extra",
        files={
            "file": (
                "arbitrary_col.xlsx",
                stream2.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert resp2.status_code == 200
    data2 = resp2.json()
    assert data2["shops_updated"] == 1
    assert any("Info_Col -> email_id (auto)" in m for m in data2["detected_mappings"])

    shop2_updated = api_client.get(f"/api/v1/shops/{s2_id}").json()
    assert shop2_updated["email_id"] == "madrascoffee@gmail.com"
    assert shop2_updated["owner_name"] == "Ravi"


def test_extra_excel_upload_detects_phone_gstin_and_custom_fields_by_content(
    api_client,
) -> None:
    s1 = api_client.post(
        "/api/v1/shops",
        json={
            "sno": 1,
            "shop_name": "Oh my Cakes",
            "shop_numbers_raw": "Shop 1",
            "agreement_date": "2026-01-01",
        },
    )
    assert s1.status_code == 201
    s1_id = s1.json()["id"]

    s2 = api_client.post(
        "/api/v1/shops",
        json={
            "sno": 2,
            "shop_name": "Madras Filter Coffee & Tiffin",
            "shop_numbers_raw": "Shop 2",
            "agreement_date": "2026-01-01",
            "contact_number": "9999988888",
        },
    )
    assert s2.status_code == 201
    s2_id = s2.json()["id"]

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "ExtraInfo"
    # Arbitrary headers for Shop Number, Phone, GSTIN, plus an unclassified column FSSAI_Code
    ws.append(["Outlet_Num", "Col_A", "Col_B", "FSSAI_Code"])
    ws.append(["Shop 1", 9876543211, "33aabcu9603r1zm", "FSSAI-101"])
    ws.append(["Shop 2", "9123456789", "33BBBCU9603R1ZN", "FSSAI-202"])
    stream = BytesIO()
    wb.save(stream)
    wb.close()

    resp = api_client.post(
        "/api/v1/upload/excel-extra",
        files={
            "file": (
                "phone_gstin_fssai.xlsx",
                stream.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["shops_updated"] == 2
    assert any("Outlet_Num -> shop_numbers (auto)" in m for m in data["detected_mappings"])
    assert any("Col_A -> contact_number (auto)" in m for m in data["detected_mappings"])
    assert any("Col_B -> gst_number (auto)" in m for m in data["detected_mappings"])

    shop1 = api_client.get(f"/api/v1/shops/{s1_id}").json()
    assert shop1["contact_number"] == "9876543211"
    assert shop1["gst_number"] == "33AABCU9603R1ZM"
    assert shop1["custom_fields"] == {"FSSAI_Code": "FSSAI-101"}

    shop2 = api_client.get(f"/api/v1/shops/{s2_id}").json()
    # Existing contact_number preserved non-destructively
    assert shop2["contact_number"] == "9999988888"
    assert shop2["gst_number"] == "33BBBCU9603R1ZN"
    assert shop2["custom_fields"] == {"FSSAI_Code": "FSSAI-202"}


def test_extra_excel_three_column_email_merge_leaves_gst_none(api_client) -> None:
    s1 = api_client.post(
        "/api/v1/shops",
        json={
            "sno": 1,
            "shop_name": "Oh my Cakes",
            "shop_numbers_raw": "Shop 1",
            "agreement_date": "2026-06-01",
        },
    ).json()
    assert s1["gst_number"] is None

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Emails"
    ws.append(["Shop Number", "Shop Name", "shop_mail"])
    ws.append(["Shop 1", "Oh my Cakes", "cakes@example.com"])
    stream = BytesIO()
    wb.save(stream)
    wb.close()

    resp = api_client.post(
        "/api/v1/upload/excel-extra",
        files={
            "file": (
                "Shop_Emails_20.xlsx",
                stream.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )
    assert resp.status_code == 200
    assert resp.json()["shops_updated"] == 1

    refreshed = api_client.get(f"/api/v1/shops/{s1['id']}").json()
    assert refreshed["email_id"] == "cakes@example.com"
    assert refreshed["gst_number"] is None
    assert refreshed["contact_number"] is None
    assert refreshed["last_updated_fields"] == ["email_id"]


