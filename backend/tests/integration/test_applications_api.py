"""Application and credential management tests."""


def test_create_application_and_credentials(client, admin_token):
    headers = {"Authorization": f"Bearer {admin_token}"}
    resp = client.post(
        "/api/v1/applications",
        headers=headers,
        json={"name": "SIGESC", "slug": "sigesc", "description": "Main ERP"},
    )
    assert resp.status_code == 201, resp.text
    app_id = resp.json()["id"]

    cred = client.post(
        f"/api/v1/applications/{app_id}/credentials",
        headers=headers,
        json={"name": "prod-key"},
    )
    assert cred.status_code == 201
    body = cred.json()
    assert "api_key" in body
    assert body["api_key"].startswith("zpi_")
    full_key = body["api_key"]
    cred_id = body["id"]

    # List must not expose full key
    listed = client.get(f"/api/v1/applications/{app_id}/credentials", headers=headers)
    assert listed.status_code == 200
    assert "api_key" not in listed.json()[0]
    assert listed.json()[0]["key_prefix"] == body["key_prefix"]

    # Revoke
    revoked = client.post(
        f"/api/v1/applications/{app_id}/credentials/{cred_id}/revoke",
        headers=headers,
    )
    assert revoked.status_code == 200
    assert revoked.json()["status"] == "REVOKED"

    # Rotated key from a new credential
    cred2 = client.post(
        f"/api/v1/applications/{app_id}/credentials",
        headers=headers,
        json={"name": "prod-key-2"},
    )
    assert cred2.status_code == 201
    rotated = client.post(
        f"/api/v1/applications/{app_id}/credentials/{cred2.json()['id']}/rotate",
        headers=headers,
    )
    assert rotated.status_code == 200
    assert rotated.json()["api_key"] != cred2.json()["api_key"]
    assert full_key  # sanity
