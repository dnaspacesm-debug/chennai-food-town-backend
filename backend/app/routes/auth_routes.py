from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pymongo.database import Database

from ..database.connection import get_database
from ..middleware.rbac import get_current_user, require_permission
from ..schemas.auth_schema import (
    LoginRequest,
    LoginResponse,
    MeResponse,
    RolePermissionsResponse,
    RolePermissionsUpdateRequest,
    UserCreateRequest,
    UserPublic,
    UserUpdateRequest,
)
from ..services.auth_service import (
    RateLimitError,
    authenticate_user,
    create_user,
    get_all_role_permissions,
    list_users,
    update_role_permissions,
    update_user,
)
from ..services.audit_service import list_audit_logs, log_audit
from ..services.invoice_pdf_service import reset_invoice_counter
from ..services.exceptions import ValidationError

router = APIRouter(tags=["Auth & RBAC"])


@router.post("/auth/login", response_model=LoginResponse, status_code=status.HTTP_200_OK)
def login_endpoint(
    payload: LoginRequest,
    request: Request,
    db: Database = Depends(get_database),
) -> LoginResponse:
    """Authenticate user credentials and return stateless Bearer token + live permissions."""
    client_ip = request.client.host if request.client else "unknown"
    try:
        result = authenticate_user(db, payload.email, payload.password, client_ip=client_ip)
        return LoginResponse(
            token=result["token"],
            user=UserPublic(**result["user"]),
            permissions=result["permissions"],
            all_roles_permissions=result["all_roles_permissions"],
        )
    except RateLimitError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
        ) from exc
    except ValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc


@router.get("/auth/me", response_model=MeResponse, status_code=status.HTTP_200_OK)
def me_endpoint(
    current_user: dict[str, Any] = Depends(get_current_user),
) -> MeResponse:
    """Return current authenticated user and live MongoDB role permissions."""
    return MeResponse(
        user=UserPublic(**current_user),
        permissions=current_user["permissions"],
        all_roles_permissions=current_user["all_roles_permissions"],
    )


@router.get("/users", response_model=list[UserPublic], status_code=status.HTTP_200_OK)
def list_users_endpoint(
    _: dict[str, Any] = Depends(require_permission("access_control", "view")),
    db: Database = Depends(get_database),
) -> list[UserPublic]:
    """List all staff user accounts without password hashes."""
    return [UserPublic(**u) for u in list_users(db)]


@router.post("/users", response_model=UserPublic, status_code=status.HTTP_201_CREATED)
def create_user_endpoint(
    payload: UserCreateRequest,
    current_user: dict[str, Any] = Depends(require_permission("access_control", "write")),
    db: Database = Depends(get_database),
) -> UserPublic:
    """Create a new staff user account (respecting Owner/Manager hierarchy)."""
    try:
        created = create_user(db, current_user["role"], payload)
        log_audit(
            "access",
            "CREATE_USER",
            f"Added user '{created['name']}' ({created['email']}) with role '{created['role']}'",
            current_user,
            target=created["email"],
            db=db,
        )
        return UserPublic(**created)
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post("/invoices/reset-counter", status_code=status.HTTP_200_OK)
def reset_invoice_counter_endpoint(
    current_user: dict[str, Any] = Depends(get_current_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    """Reset the sequential GST tax invoice counter so the next invoice number is 0 (Owner only)."""
    if current_user.get("role") != "Owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Owner can reset the invoice counter.",
        )
    next_invoice_no = reset_invoice_counter(db)
    return {
        "status": "ok",
        "next_invoice_no": next_invoice_no,
        "message": "Invoice counter reset; next generated invoice will be 0.",
    }


@router.get("/audit-logs", status_code=status.HTTP_200_OK)
def get_audit_logs_endpoint(
    module: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    current_user: dict[str, Any] = Depends(get_current_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    """Read-only audit log feed restricted strictly to Owner and Manager."""
    if current_user.get("role") not in {"Owner", "Manager"}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Owner and Manager can view audit logs.",
        )
    return list_audit_logs(db, module=module, page=page, limit=limit)


@router.put("/users/{user_id}", response_model=UserPublic, status_code=status.HTTP_200_OK)
def update_user_endpoint(
    user_id: str,
    payload: UserUpdateRequest,
    current_user: dict[str, Any] = Depends(require_permission("access_control", "write")),
    db: Database = Depends(get_database),
) -> UserPublic:
    """Update user name, role, assigned shops, active status, or password."""
    try:
        updated = update_user(db, current_user["role"], user_id, payload)
        if (
            payload.is_active is not None
            and payload.role is None
            and payload.name is None
            and payload.email is None
            and payload.assigned_shops is None
            and payload.password is None
        ):
            act = "ENABLE_USER" if updated["is_active"] else "DISABLE_USER"
            verb = "Enabled" if updated["is_active"] else "Disabled"
            desc = f"{verb} user '{updated['name']}' ({updated['email']})"
        elif (
            payload.role is not None
            and payload.name is None
            and payload.email is None
            and payload.is_active is None
            and payload.assigned_shops is None
            and payload.password is None
        ):
            act = "CHANGE_ROLE"
            desc = f"Changed role for '{updated['name']}' ({updated['email']}) to '{updated['role']}'"
        else:
            act = "UPDATE_USER"
            desc = f"Updated user '{updated['name']}' ({updated['email']})"
        log_audit("access", act, desc, current_user, target=updated["email"], db=db)
        return UserPublic(**updated)
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post("/invoices/reset-counter", status_code=status.HTTP_200_OK)
def reset_invoice_counter_endpoint(
    current_user: dict[str, Any] = Depends(get_current_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    """Reset the sequential GST tax invoice counter so the next invoice number is 0 (Owner only)."""
    if current_user.get("role") != "Owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Owner can reset the invoice counter.",
        )
    next_invoice_no = reset_invoice_counter(db)
    return {
        "status": "ok",
        "next_invoice_no": next_invoice_no,
        "message": "Invoice counter reset; next generated invoice will be 0.",
    }


@router.get("/audit-logs", status_code=status.HTTP_200_OK)
def get_audit_logs_endpoint(
    module: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    current_user: dict[str, Any] = Depends(get_current_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    """Read-only audit log feed restricted strictly to Owner and Manager."""
    if current_user.get("role") not in {"Owner", "Manager"}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Owner and Manager can view audit logs.",
        )
    return list_audit_logs(db, module=module, page=page, limit=limit)


@router.get(
    "/roles/permissions",
    response_model=RolePermissionsResponse,
    status_code=status.HTTP_200_OK,
)
def get_role_permissions_endpoint(
    _: dict[str, Any] = Depends(require_permission("access_control", "view")),
    db: Database = Depends(get_database),
) -> RolePermissionsResponse:
    """Return all 5 role permission matrices."""
    perms = get_all_role_permissions(db)
    return RolePermissionsResponse(all_roles_permissions=perms)


@router.put(
    "/roles/permissions",
    response_model=RolePermissionsResponse,
    status_code=status.HTTP_200_OK,
)
def update_role_permissions_endpoint(
    payload: RolePermissionsUpdateRequest,
    current_user: dict[str, Any] = Depends(require_permission("access_control", "write")),
    db: Database = Depends(get_database),
) -> RolePermissionsResponse:
    """Update role permissions in MongoDB (enforcing Owner/Manager hierarchy)."""
    try:
        perms = update_role_permissions(
            db, current_user["role"], payload.permissions_by_role
        )
        log_audit(
            "access",
            "SAVE_PERMISSIONS",
            "Saved role permissions matrix",
            current_user,
            db=db,
        )
        return RolePermissionsResponse(all_roles_permissions=perms)
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc


@router.post("/invoices/reset-counter", status_code=status.HTTP_200_OK)
def reset_invoice_counter_endpoint(
    current_user: dict[str, Any] = Depends(get_current_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    """Reset the sequential GST tax invoice counter so the next invoice number is 0 (Owner only)."""
    if current_user.get("role") != "Owner":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Owner can reset the invoice counter.",
        )
    next_invoice_no = reset_invoice_counter(db)
    return {
        "status": "ok",
        "next_invoice_no": next_invoice_no,
        "message": "Invoice counter reset; next generated invoice will be 0.",
    }


@router.get("/audit-logs", status_code=status.HTTP_200_OK)
def get_audit_logs_endpoint(
    module: Optional[str] = Query(default=None),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    current_user: dict[str, Any] = Depends(get_current_user),
    db: Database = Depends(get_database),
) -> dict[str, Any]:
    """Read-only audit log feed restricted strictly to Owner and Manager."""
    if current_user.get("role") not in {"Owner", "Manager"}:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only Owner and Manager can view audit logs.",
        )
    return list_audit_logs(db, module=module, page=page, limit=limit)
