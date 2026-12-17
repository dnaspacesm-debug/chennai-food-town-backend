import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any, Optional

from pymongo import ASCENDING
from pymongo.database import Database

from ..config.settings import get_settings
from ..models.common import ensure_index_if_missing, parse_object_id, serialize_mongo_doc
from ..utils.date_helpers import utc_now
from .exceptions import ConflictError, ResourceNotFoundError, ValidationError

USERS_COLLECTION = "users"
ROLE_PERMISSIONS_COLLECTION = "role_permissions"

ROLES: tuple[str, ...] = (
    "Owner",
    "Manager",
    "Finance Team",
    "Store Manager",
    "Store Incharge",
)
MODULES: tuple[str, ...] = (
    "overview",
    "upload",
    "shops",
    "eb",
    "billing",
    "access_control",
)
LEVEL_RANK: dict[str, int] = {"none": 0, "view": 1, "write": 2}

DEFAULT_ROLE_PERMISSIONS: dict[str, dict[str, str]] = {
    "Owner": {
        "overview": "write",
        "upload": "write",
        "shops": "write",
        "eb": "write",
        "billing": "write",
        "access_control": "write",
    },
    "Manager": {
        "overview": "write",
        "upload": "write",
        "shops": "write",
        "eb": "write",
        "billing": "write",
        "access_control": "write",
    },
    "Finance Team": {
        "overview": "write",
        "upload": "view",
        "shops": "view",
        "eb": "view",
        "billing": "write",
        "access_control": "none",
    },
    "Store Manager": {
        "overview": "view",
        "upload": "none",
        "shops": "write",
        "eb": "write",
        "billing": "view",
        "access_control": "none",
    },
    "Store Incharge": {
        "overview": "view",
        "upload": "none",
        "shops": "view",
        "eb": "write",
        "billing": "none",
        "access_control": "none",
    },
}

DEFAULT_USERS: list[dict[str, Any]] = [
    ("MD / Owner", "owner@chennaifoodtown.com", "Owner@123", "Owner"),
    ("Operations Manager", "manager@chennaifoodtown.com", "Manager@123", "Manager"),
    ("Finance Executive", "finance@chennaifoodtown.com", "Finance@123", "Finance Team"),
    ("Store Manager", "storemanager@chennaifoodtown.com", "StoreMgr@123", "Store Manager"),
    ("Store Incharge", "incharge@chennaifoodtown.com", "Incharge@123", "Store Incharge"),
]


def hash_password(password: str) -> str:
    salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000)
    return f"{salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    if "$" not in (stored_hash or ""):
        return False
    salt, expected_hex = stored_hash.split("$", 1)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000)
    return hmac.compare_digest(dk.hex(), expected_hex)


def _get_secret_key() -> str:
    return (
        os.getenv("JWT_SECRET_KEY")
        or os.getenv("APP_SECRET_KEY")
        or get_settings().AUTH_SECRET_KEY
    )


class RateLimitError(Exception):
    """Raised when login rate limit is exceeded."""


_LOGIN_ATTEMPTS: dict[str, list[float]] = {}
_RATE_LIMIT_MAX_ATTEMPTS = 5
_RATE_LIMIT_WINDOW_SECONDS = 300


def _check_rate_limit(key: str) -> None:
    now = time.time()
    attempts = [t for t in _LOGIN_ATTEMPTS.get(key, []) if now - t < _RATE_LIMIT_WINDOW_SECONDS]
    _LOGIN_ATTEMPTS[key] = attempts
    if len(attempts) >= _RATE_LIMIT_MAX_ATTEMPTS:
        raise RateLimitError("Too many failed login attempts. Try again in 5 minutes.")


def _record_failed_attempt(key: str) -> None:
    now = time.time()
    attempts = [t for t in _LOGIN_ATTEMPTS.get(key, []) if now - t < _RATE_LIMIT_WINDOW_SECONDS]
    attempts.append(now)
    _LOGIN_ATTEMPTS[key] = attempts


def _clear_failed_attempts(key: str) -> None:
    _LOGIN_ATTEMPTS.pop(key, None)


def create_access_token(
    user_id: str, email: str, role: str, token_version: int = 0
) -> str:
    settings = get_settings()
    now = int(time.time())
    payload = {
        "sub": user_id,
        "email": email,
        "role": role,
        "ver": int(token_version),
        "iat": now,
        "exp": now + int(settings.AUTH_TOKEN_TTL_SECONDS),
    }
    raw_json = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    b64_payload = base64.urlsafe_b64encode(raw_json).decode("ascii").rstrip("=")
    sig = hmac.new(
        _get_secret_key().encode("utf-8"),
        b64_payload.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()
    return f"{b64_payload}.{sig}"


def decode_access_token(token: str) -> Optional[dict[str, Any]]:
    if not token or "." not in token:
        return None
    b64_payload, sig = token.split(".", 1)
    expected_sig = hmac.new(
        _get_secret_key().encode("utf-8"),
        b64_payload.encode("ascii"),
        hashlib.sha256,
    ).hexdigest()
    if not hmac.compare_digest(sig, expected_sig):
        return None
    padding = "=" * (-len(b64_payload) % 4)
    try:
        data = json.loads(base64.urlsafe_b64decode(b64_payload + padding).decode("utf-8"))
    except Exception:
        return None
    if int(data.get("exp", 0)) < int(time.time()):
        return None
    return data


def _serialize_user(doc: dict[str, Any]) -> dict[str, Any]:
    s = serialize_mongo_doc(doc)
    s.pop("password_hash", None)
    s.setdefault("assigned_shops", [])
    s.setdefault("is_active", True)
    return s


def ensure_auth_seeded(db: Database) -> None:
    """Ensure unique indexes and seed default role_permissions & users when empty."""
    users_col = db[USERS_COLLECTION]
    perms_col = db[ROLE_PERMISSIONS_COLLECTION]
    ensure_index_if_missing(users_col, [("email", ASCENDING)], unique=True)
    ensure_index_if_missing(perms_col, [("role", ASCENDING)], unique=True)

    if perms_col.count_documents({}) == 0:
        now = utc_now()
        for role_name, perms in DEFAULT_ROLE_PERMISSIONS.items():
            perms_col.insert_one(
                {
                    "role": role_name,
                    "permissions": dict(perms),
                    "updated_at": now,
                }
            )

    if users_col.count_documents({}) == 0:
        now = utc_now()
        for name, email, raw_pw, role in DEFAULT_USERS:
            users_col.insert_one(
                {
                    "name": name,
                    "email": email.lower(),
                    "password_hash": hash_password(raw_pw),
                    "role": role,
                    "assigned_shops": [],
                    "is_active": True,
                    "created_at": now,
                }
            )


def get_all_role_permissions(db: Database) -> dict[str, dict[str, str]]:
    ensure_auth_seeded(db)
    result: dict[str, dict[str, str]] = {
        r: dict(DEFAULT_ROLE_PERMISSIONS[r]) for r in ROLES
    }
    for doc in db[ROLE_PERMISSIONS_COLLECTION].find():
        role = doc.get("role")
        if role in result and isinstance(doc.get("permissions"), dict):
            result[role] = {
                m: doc["permissions"].get(m, DEFAULT_ROLE_PERMISSIONS[role][m])
                for m in MODULES
            }
    # Owner always locked to full write
    result["Owner"] = {m: "write" for m in MODULES}
    return result


def authenticate_user(
    db: Database, email: str, password: str, client_ip: str = "unknown"
) -> dict[str, Any]:
    ensure_auth_seeded(db)
    norm_email = (email or "").strip().lower()
    rate_key = f"{client_ip}:{norm_email}"
    _check_rate_limit(rate_key)

    user_doc = db[USERS_COLLECTION].find_one({"email": norm_email})
    if user_doc is None or not verify_password(password, user_doc.get("password_hash", "")):
        _record_failed_attempt(rate_key)
        raise ValidationError("Invalid email or password.")
    if not user_doc.get("is_active", True):
        _record_failed_attempt(rate_key)
        raise ValidationError("Invalid email or password.")

    _clear_failed_attempts(rate_key)
    user = _serialize_user(user_doc)
    all_perms = get_all_role_permissions(db)
    role_perms = all_perms.get(user["role"], {m: "none" for m in MODULES})
    token = create_access_token(
        user["id"],
        user["email"],
        user["role"],
        token_version=int(user_doc.get("token_version", 0)),
    )
    return {
        "token": token,
        "user": user,
        "permissions": role_perms,
        "all_roles_permissions": all_perms,
    }


def list_users(db: Database) -> list[dict[str, Any]]:
    ensure_auth_seeded(db)
    return [_serialize_user(doc) for doc in db[USERS_COLLECTION].find()]


def create_user(db: Database, actor_role: str, payload: Any) -> dict[str, Any]:
    ensure_auth_seeded(db)
    if actor_role == "Manager" and payload.role == "Owner":
        raise PermissionError("Managers cannot create Owner accounts.")

    norm_email = payload.email.strip().lower()
    if db[USERS_COLLECTION].find_one({"email": norm_email}) is not None:
        raise ConflictError(f"User with email '{norm_email}' already exists.")

    if len(payload.password or "") < 8:
        raise ValidationError("Password must be at least 8 characters long.")

    doc = {
        "name": payload.name.strip(),
        "email": norm_email,
        "password_hash": hash_password(payload.password),
        "role": payload.role,
        "assigned_shops": list(payload.assigned_shops or []),
        "is_active": bool(payload.is_active),
        "token_version": 0,
        "created_at": utc_now(),
    }
    res = db[USERS_COLLECTION].insert_one(doc)
    created = db[USERS_COLLECTION].find_one({"_id": res.inserted_id})
    assert created is not None
    return _serialize_user(created)


def update_user(db: Database, actor_role: str, user_id: str, payload: Any) -> dict[str, Any]:
    ensure_auth_seeded(db)
    if actor_role not in {"Owner", "Manager"}:
        raise PermissionError("Only Owner or Manager can edit staff accounts.")

    try:
        oid = parse_object_id(user_id)
    except ValueError as exc:
        raise ValidationError(str(exc)) from exc

    existing = db[USERS_COLLECTION].find_one({"_id": oid})
    if existing is None:
        raise ResourceNotFoundError(f"User '{user_id}' not found.")

    if actor_role == "Manager":
        if existing.get("role") == "Owner" or payload.role == "Owner":
            raise PermissionError("Managers cannot modify Owner accounts or assign Owner role.")

    updates: dict[str, Any] = {}
    if payload.name is not None:
        cleaned_name = payload.name.strip()
        if not cleaned_name:
            raise ValidationError("Name cannot be empty.")
        updates["name"] = cleaned_name
    if payload.email is not None:
        norm_email = payload.email.strip().lower()
        dup = db[USERS_COLLECTION].find_one({"email": norm_email})
        if dup is not None and dup.get("_id") != oid:
            raise ConflictError("Email already in use by another user.")
        updates["email"] = norm_email
    if payload.role is not None:
        updates["role"] = payload.role
    if payload.assigned_shops is not None:
        updates["assigned_shops"] = list(payload.assigned_shops)
    if payload.is_active is not None:
        if existing.get("role") == "Owner" and not bool(payload.is_active):
            raise ValidationError("The Owner account cannot be disabled.")
        updates["is_active"] = bool(payload.is_active)
        if not updates["is_active"]:
            updates["token_version"] = int(existing.get("token_version", 0)) + 1
    if payload.password:
        if len(payload.password) < 8:
            raise ValidationError("Password must be at least 8 characters long.")
        updates["password_hash"] = hash_password(payload.password)
        updates["token_version"] = int(existing.get("token_version", 0)) + 1

    if updates:
        db[USERS_COLLECTION].update_one({"_id": oid}, {"$set": updates})
    updated = db[USERS_COLLECTION].find_one({"_id": oid})
    assert updated is not None
    return _serialize_user(updated)


def update_role_permissions(
    db: Database,
    actor_role: str,
    permissions_by_role: dict[str, dict[str, str]],
) -> dict[str, dict[str, str]]:
    ensure_auth_seeded(db)
    now = utc_now()
    for role_name, mod_map in permissions_by_role.items():
        if role_name not in ROLES:
            raise ValidationError(f"Unknown role '{role_name}'.")
        if role_name == "Owner":
            continue  # Owner always locked to write
        if actor_role == "Manager" and role_name in {"Owner", "Manager"}:
            raise PermissionError("Managers cannot modify Owner or Manager permissions.")

        existing_doc = db[ROLE_PERMISSIONS_COLLECTION].find_one({"role": role_name})
        merged = dict(
            (existing_doc or {}).get("permissions") or DEFAULT_ROLE_PERMISSIONS[role_name]
        )
        for mod, lvl in mod_map.items():
            if mod not in MODULES or lvl not in LEVEL_RANK:
                raise ValidationError(f"Invalid module/level: {mod}={lvl}")
            merged[mod] = lvl

        if existing_doc is not None:
            db[ROLE_PERMISSIONS_COLLECTION].update_one(
                {"_id": existing_doc["_id"]},
                {"$set": {"permissions": merged, "updated_at": now}},
            )
        else:
            db[ROLE_PERMISSIONS_COLLECTION].insert_one(
                {"role": role_name, "permissions": merged, "updated_at": now}
            )

    return get_all_role_permissions(db)
