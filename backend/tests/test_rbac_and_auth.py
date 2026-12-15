def _login_headers(client, email: str, password: str) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['token']}"}


def test_auth_seeding_login_and_me(api_client, fake_db) -> None:
    # Default 5 roles & 5 users seeded
    assert fake_db["role_permissions"].count_documents({}) == 5
    assert fake_db["users"].count_documents({}) == 5

    me = api_client.get("/api/auth/me")
    assert me.status_code == 200
    assert me.json()["user"]["role"] == "Owner"
    assert me.json()["permissions"]["access_control"] == "write"

    bad = api_client.post(
        "/api/auth/login",
        json={"email": "owner@chennaifoodtown.com", "password": "WrongPassword"},
    )
    assert bad.status_code == 401


def test_rbac_route_enforcement_and_dynamic_permissions(api_client) -> None:
    # Unauthenticated request -> 401
    unauth = api_client.get("/api/v1/shops", headers={"Authorization": ""})
    assert unauth.status_code == 401

    # Store Incharge has billing: none, upload: none, access_control: none, eb: write
    incharge_headers = _login_headers(
        api_client, "incharge@chennaifoodtown.com", "Incharge@123"
    )
    assert api_client.get("/api/v1/bills", headers=incharge_headers).status_code == 403
    assert api_client.get("/api/users", headers=incharge_headers).status_code == 403
    assert api_client.get("/api/v1/shops", headers=incharge_headers).status_code == 200

    # Owner dynamically grants Store Incharge 'view' on billing
    upd = api_client.put(
        "/api/roles/permissions",
        json={"permissions_by_role": {"Store Incharge": {"billing": "view"}}},
    )
    assert upd.status_code == 200
    assert upd.json()["all_roles_permissions"]["Store Incharge"]["billing"] == "view"

    # Now Store Incharge can GET bills (view) but still cannot POST generate (write)
    assert api_client.get("/api/v1/bills", headers=incharge_headers).status_code == 200
    assert (
        api_client.post(
            "/api/v1/bills/generate",
            json={"billing_month": "2026-12"},
            headers=incharge_headers,
        ).status_code
        == 403
    )


def test_rbac_hierarchy_manager_cannot_edit_owner_or_manager(api_client) -> None:
    mgr_headers = _login_headers(
        api_client, "manager@chennaifoodtown.com", "Manager@123"
    )

    # Manager cannot modify Manager permissions
    bad_perm = api_client.put(
        "/api/roles/permissions",
        json={"permissions_by_role": {"Manager": {"billing": "none"}}},
        headers=mgr_headers,
    )
    assert bad_perm.status_code == 403

    # Manager cannot create Owner user
    bad_user = api_client.post(
        "/api/users",
        json={
            "name": "Fake Owner",
            "email": "fakeowner@chennaifoodtown.com",
            "password": "Password@123",
            "role": "Owner",
        },
        headers=mgr_headers,
    )
    assert bad_user.status_code == 403

    # Manager CAN create Store Incharge user
    ok_user = api_client.post(
        "/api/users",
        json={
            "name": "New Incharge",
            "email": "newincharge@chennaifoodtown.com",
            "password": "Password@123",
            "role": "Store Incharge",
            "assigned_shops": ["Shop 1"],
        },
        headers=mgr_headers,
    )
    assert ok_user.status_code == 201
    assert ok_user.json()["assigned_shops"] == ["Shop 1"]


def test_owner_and_manager_user_edit_with_email_password_and_rbac_guards(api_client):
    owner_headers = _login_headers(api_client, "owner@chennaifoodtown.com", "Owner@123")
    mgr_headers = _login_headers(api_client, "manager@chennaifoodtown.com", "Manager@123")
    fin_headers = _login_headers(api_client, "finance@chennaifoodtown.com", "Finance@123")

    users_resp = api_client.get("/api/users", headers=owner_headers)
    assert users_resp.status_code == 200
    users = users_resp.json()

    owner_user = next(u for u in users if u["role"] == "Owner")
    finance_user = next(u for u in users if u["role"] == "Finance Team")

    # Owner edits Finance Team user's name, email, and password
    edit_resp = api_client.put(
        f"/api/users/{finance_user['id']}",
        json={
            "name": "Finance Lead Updated",
            "email": "finance.updated@chennaifoodtown.com",
            "password": "NewFinance@123",
        },
        headers=owner_headers,
    )
    assert edit_resp.status_code == 200
    assert edit_resp.json()["name"] == "Finance Lead Updated"
    assert edit_resp.json()["email"] == "finance.updated@chennaifoodtown.com"

    # Edited user can log in with the new email and password
    new_login = api_client.post(
        "/api/auth/login",
        json={"email": "finance.updated@chennaifoodtown.com", "password": "NewFinance@123"},
    )
    assert new_login.status_code == 200

    # Duplicate email on edit returns 409
    dup_resp = api_client.put(
        f"/api/users/{finance_user['id']}",
        json={"email": "manager@chennaifoodtown.com"},
        headers=owner_headers,
    )
    assert dup_resp.status_code == 409

    # Manager can edit Finance Team user, but cannot edit Owner
    mgr_edit_fin = api_client.put(
        f"/api/users/{finance_user['id']}",
        json={"name": "Finance By Manager"},
        headers=mgr_headers,
    )
    assert mgr_edit_fin.status_code == 200
    assert mgr_edit_fin.json()["name"] == "Finance By Manager"

    mgr_edit_owner = api_client.put(
        f"/api/users/{owner_user['id']}",
        json={"name": "Hacked Owner"},
        headers=mgr_headers,
    )
    assert mgr_edit_owner.status_code == 403

    # Finance Team cannot edit users (re-login with updated password since token_version bumped)
    fin_headers_new = _login_headers(
        api_client, "finance.updated@chennaifoodtown.com", "NewFinance@123"
    )
    fin_edit = api_client.put(
        f"/api/users/{finance_user['id']}",
        json={"name": "Self Edit"},
        headers=fin_headers_new,
    )
    assert fin_edit.status_code == 403

