"""Safely deduplicate shops in MongoDB by normalized shop_number, keeping the latest/most complete record."""

from collections import defaultdict
from datetime import datetime
from typing import Any

from app.database.collections import EB_READINGS_COLLECTION, MONTHLY_BILLS_COLLECTION
from app.database.connection import close_mongo_connection, connect_to_mongo, get_database
from app.models.shop_model import SHOPS_COLLECTION
from app.utils.parsers import parse_shop_numbers


def _completeness_score(doc: dict[str, Any]) -> tuple[int, str, str]:
    non_empty = sum(
        1
        for k, v in doc.items()
        if k not in {"_id", "aliases"} and v not in (None, "", [], 0, 0.0)
    )
    ts = doc.get("updated_at") or doc.get("created_at") or datetime.min
    ts_str = ts.isoformat() if hasattr(ts, "isoformat") else str(ts)
    return (non_empty, ts_str, str(doc.get("_id", "")))


def main() -> None:
    connect_to_mongo()
    try:
        db = get_database()
        shops_col = db[SHOPS_COLLECTION]
        bills_col = db[MONTHLY_BILLS_COLLECTION]
        eb_col = db[EB_READINGS_COLLECTION]

        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for doc in shops_col.find():
            nums = doc.get("shop_numbers") or parse_shop_numbers(doc.get("shop_numbers_raw"))
            key = str(nums[0]).strip().lower() if nums else f"__id_{doc['_id']}"
            grouped[key].append(doc)

        removed_shops = 0
        for key, docs in grouped.items():
            if len(docs) <= 1:
                continue
            docs_sorted = sorted(docs, key=_completeness_score, reverse=True)
            keeper = docs_sorted[0]
            keeper_id = str(keeper["_id"])
            duplicates = docs_sorted[1:]

            for dup in duplicates:
                dup_id = str(dup["_id"])
                for col in (bills_col, eb_col):
                    for rec in list(col.find({"shop_id": dup_id})):
                        month = rec.get("billing_month")
                        existing_for_keeper = col.find_one(
                            {"shop_id": keeper_id, "billing_month": month}
                        )
                        if existing_for_keeper is None:
                            col.update_one(
                                {"_id": rec["_id"]},
                                {
                                    "$set": {
                                        "shop_id": keeper_id,
                                        "shop_name": keeper.get("shop_name"),
                                        "shop_numbers": keeper.get("shop_numbers", []),
                                    }
                                },
                            )
                        else:
                            col.delete_one({"_id": rec["_id"]})

                shops_col.delete_one({"_id": dup["_id"]})
                removed_shops += 1
                print(
                    f"Removed duplicate for '{key}': _id={dup_id} (name={dup.get('shop_name')!r}), "
                    f"kept _id={keeper_id} (name={keeper.get('shop_name')!r})"
                )

        remaining = shops_col.count_documents({})
        print(f"Cleanup complete. Removed {removed_shops} duplicate shop(s). Total shops remaining: {remaining}")
    finally:
        close_mongo_connection()


if __name__ == "__main__":
    main()
