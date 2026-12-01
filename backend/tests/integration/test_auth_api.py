"""Authentication API tests."""


def test_bootstrap_and_login(client):
    # Ensure clean DB — bootstrap should work when no admins
    resp = client.post(
        "/api/v1/auth/bootstrap",
        json={
            "bootstrap_token": "test-bootstrap-token-12345",
            "tenant_name": "ZYVO Demo",
            "tenant_slug": "zyvo-demo",
            "email": "admin@zyvo.example.com",
            "full_name": "ZYVO Admin",
            "password": "super-secure-pass",
        },
    )
    # May conflict if tenant_admin fixture already created users in other tests;
    # this test uses fresh client/db per fixture so should be 201
    assert resp.status_code == 201, resp.text
    assert resp.json()["email"] == "admin@zyvo.example.com"

    # Second bootstrap must fail
    resp2 = client.post(
        "/api/v1/auth/bootstrap",
        json={
            "bootstrap_token": "test-bootstrap-token-12345",
            "tenant_name": "Other",
            "tenant_slug": "other",
            "email": "other@zyvo.example.com",
            "full_name": "Other",
            "password": "super-secure-pass",
        },
    )
    assert resp2.status_code == 409

    login = client.post(
        "/api/v1/auth/login",
        json={"email": "admin@zyvo.example.com", "password": "super-secure-pass"},
    )
    assert login.status_code == 200
    token = login.json()["access_token"]
    me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200
    assert me.json()["email"] == "admin@zyvo.example.com"


def test_login_failure(client, tenant_admin):
    resp = client.post(
        "/api/v1/auth/login",
        json={"email": "admin@example.com", "password": "wrong-password"},
    )
    assert resp.status_code == 401


def test_invalid_bootstrap_token(client):
    resp = client.post(
        "/api/v1/auth/bootstrap",
        json={
            "bootstrap_token": "wrong-token-xxxxx",
            "tenant_name": "Invalid",
            "tenant_slug": "x-tenant",
            "email": "a@example.com",
            "full_name": "Admin User",
            "password": "password12345",
        },
    )
    assert resp.status_code == 403
