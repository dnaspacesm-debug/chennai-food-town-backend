from datetime import datetime, timezone
from typing import Any, Optional

from pymongo import DESCENDING
from pymongo.database import Database

from ..database.collections import AUDIT_LOGS_COLLECTION
from ..database.connection import get_database
from ..models.common import ensure_index_if_missing

VALID_AUDIT_MODULES = {"overview", "shops", "eb", "billing", "access"}


def ensure_audit_log_indexes(db: Database) -> None:
    """Ensure indexes on module and created_at for fast read-only audit queries."""
    col = db[AUDIT_LOGS_COLLECTION]
    ensure_index_if_missing(col, [("created_at", DESCENDING)])
    ensure_index_if_missing(col, [("module", DESCENDING), ("created_at", DESCENDING)])


def log_audit(
    module: str,
    action: str,
    description: str,
    actor_user: Optional[dict[str, Any]],
    target: Optional[str] = None,
    details: Optional[dict[str, Any]] = None,
    *,
    db: Optional[Database] = None,
) -> Optional[dict[str, Any]]:
    """
    Append an immutable audit log entry to the `audit_logs` collection.
    Never raises on logging failure so primary business operations are not disrupted.
    """
    try:
        database = db if db is not None else get_database()
        ensure_audit_log_indexes(database)
        if not actor_user or not isinstance(actor_user, dict):
            raise ValueError("Authenticated actor_user is required for audit logging.")
        actor_name = str(actor_user.get("name") or "").strip()
        actor_email = str(actor_user.get("email") or "").strip()
        actor_role = str(actor_user.get("role") or "").strip()
        preview_role = str(actor_user.get("preview_role") or "").strip()
        if actor_role == "Owner" and preview_role:
            actor_role = preview_role
            actor_name = preview_role
        elif actor_role == "Owner" and actor_name in {"", "MD / Owner", "Owner"}:
            actor_name = "MD"
        doc: dict[str, Any] = {
            "module": module if module in VALID_AUDIT_MODULES else "overview",
            "action": str(action or "").strip().upper(),
            "description": str(description or "").strip(),
            "actor_name": actor_name or actor_email or "Unknown",
            "actor_email": actor_email,
            "actor_role": actor_role or "Unknown",
            "target": str(target).strip() if target is not None else None,
            "details": details if isinstance(details, dict) else None,
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        database[AUDIT_LOGS_COLLECTION].insert_one(doc)
        return doc
    except Exception:
        return None


def list_audit_logs(
    db: Database,
    *,
    module: Optional[str] = None,
    page: int = 1,
    limit: int = 50,
) -> dict[str, Any]:
    """Return paginated audit logs sorted newest-first (`created_at: -1`)."""
    ensure_audit_log_indexes(db)
    query: dict[str, Any] = {}
    if module and module.strip():
        query["module"] = module.strip().lower()

    col = db[AUDIT_LOGS_COLLECTION]
    total = col.count_documents(query)
    skip = (max(1, page) - 1) * max(1, limit)
    cursor = col.find(query).sort("created_at", DESCENDING)
    if hasattr(cursor, "skip") and hasattr(cursor, "limit"):
        docs = list(cursor.skip(skip).limit(limit))
    else:
        docs = list(cursor)[skip : skip + limit]

    items: list[dict[str, Any]] = []
    for doc in docs:
        items.append(
            {
                "id": str(doc.get("_id", "")),
                "module": doc.get("module", "overview"),
                "action": doc.get("action", ""),
                "description": doc.get("description", ""),
                "actor_name": doc.get("actor_name", ""),
                "actor_email": doc.get("actor_email", ""),
                "actor_role": doc.get("actor_role", ""),
                "target": doc.get("target"),
                "details": doc.get("details"),
                "created_at": doc.get("created_at", ""),
            }
        )
    return {
        "items": items,
        "total": total,
        "page": page,
        "limit": limit,
    }
