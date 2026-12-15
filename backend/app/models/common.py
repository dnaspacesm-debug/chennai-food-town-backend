from datetime import date, datetime
from typing import Any

from bson import ObjectId
from pymongo.errors import OperationFailure

INDEX_CONFLICT_ERROR_CODES = {85, 86}


def ensure_index_if_missing(
    collection: Any,
    keys: list[tuple[str, int]],
    *,
    unique: bool = False,
) -> None:
    """
    Create a MongoDB index only if no index with the exact same key specification exists.
    Safely ignores OperationFailure codes 85 (IndexOptionsConflict) and 86 (IndexKeySpecsConflict).
    """
    target_keys = [(field, direction) for field, direction in keys]
    if hasattr(collection, "index_information"):
        existing_indexes = collection.index_information()
        for info in existing_indexes.values():
            if list(info.get("key", [])) == target_keys:
                return

    try:
        collection.create_index(target_keys, unique=unique)
    except OperationFailure as exc:
        if exc.code in INDEX_CONFLICT_ERROR_CODES:
            return
        raise


def parse_object_id(id_str: str) -> ObjectId:
    """Validate and convert a hex string into a BSON ObjectId."""
    if not ObjectId.is_valid(id_str):
        raise ValueError(f"Invalid ObjectId: '{id_str}'.")
    return ObjectId(id_str)


def serialize_mongo_doc(doc: dict[str, Any]) -> dict[str, Any]:
    """Convert a MongoDB document into a JSON-serializable dict with string 'id'."""
    serialized = dict(doc)
    raw_id = serialized.pop("_id", None)
    if raw_id is not None:
        serialized["id"] = str(raw_id)
    for key, val in list(serialized.items()):
        if isinstance(val, datetime):
            serialized[key] = val
        elif isinstance(val, date):
            serialized[key] = val.isoformat()
    return serialized

