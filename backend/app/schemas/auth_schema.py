from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field

RoleName = Literal["Owner", "Manager", "Finance Team", "Store Manager", "Store Incharge"]
AccessLevel = Literal["none", "view", "write"]


class LoginRequest(BaseModel):
    email: str = Field(..., min_length=3)
    password: str = Field(..., min_length=1)


class UserPublic(BaseModel):
    id: str
    name: str
    email: str
    role: str
    assigned_shops: list[str] = Field(default_factory=list)
    is_active: bool = True
    created_at: Optional[datetime] = None


class LoginResponse(BaseModel):
    token: str
    user: UserPublic
    permissions: dict[str, str]
    all_roles_permissions: dict[str, dict[str, str]]


class MeResponse(BaseModel):
    user: UserPublic
    permissions: dict[str, str]
    all_roles_permissions: dict[str, dict[str, str]]


class UserCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    email: str = Field(..., min_length=3, max_length=180)
    password: str = Field(..., min_length=4, max_length=128)
    role: RoleName
    assigned_shops: list[str] = Field(default_factory=list)
    is_active: bool = True


class UserUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    email: Optional[str] = Field(default=None, min_length=3, max_length=180)
    role: Optional[RoleName] = None
    assigned_shops: Optional[list[str]] = None
    is_active: Optional[bool] = None
    password: Optional[str] = Field(default=None, min_length=4, max_length=128)


class RolePermissionsUpdateRequest(BaseModel):
    permissions_by_role: dict[str, dict[str, AccessLevel]]


class RolePermissionsResponse(BaseModel):
    all_roles_permissions: dict[str, dict[str, str]]
    raw: dict[str, Any] = Field(default_factory=dict)
