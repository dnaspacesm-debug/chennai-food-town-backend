from typing import Any, Callable, Literal, Optional

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pymongo.database import Database

from ..database.connection import get_database
from ..models.common import parse_object_id
from ..services.auth_service import (
    LEVEL_RANK,
    MODULES,
    USERS_COLLECTION,
    _serialize_user,
    decode_access_token,
    ensure_auth_seeded,
    get_all_role_permissions,
)

_bearer_scheme = HTTPBearer(auto_error=False)


def get_current_user(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer_scheme),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    """Validate Bearer token and return active user + live role permissions."""
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )

    payload = decode_access_token(credentials.credentials)
    if payload is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired session token.",
        )

    ensure_auth_seeded(db)
    user_id = str(payload.get("sub") or "")
    try:
        oid = parse_object_id(user_id)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid session token.",
        ) from exc

    user_doc = db[USERS_COLLECTION].find_one({"_id": oid})
    if user_doc is None or not user_doc.get("is_active", True):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="User account is inactive or no longer exists.",
        )

    user = _serialize_user(user_doc)
    all_perms = get_all_role_permissions(db)
    user["permissions"] = all_perms.get(user["role"], {m: "none" for m in MODULES})
    user["all_roles_permissions"] = all_perms
    preview_hdr = (request.headers.get("X-Preview-Role") or "").strip()
    if user["role"] == "Owner" and preview_hdr and preview_hdr in all_perms:
        user["preview_role"] = preview_hdr
    return user


def require_permission(
    module: str,
    min_level: Literal["view", "write"],
) -> Callable[..., dict[str, Any]]:
    """FastAPI dependency enforcing module-level RBAC ('view' or 'write')."""

    def _dependency(
        current_user: dict[str, Any] = Depends(get_current_user),
    ) -> dict[str, Any]:
        perms = current_user.get("permissions", {})
        actual_level = perms.get(module, "none")
        if LEVEL_RANK.get(actual_level, 0) < LEVEL_RANK[min_level]:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"Access denied: '{current_user['role']}' requires "
                    f"'{min_level}' permission for '{module}'."
                ),
            )
        return current_user

    return _dependency
