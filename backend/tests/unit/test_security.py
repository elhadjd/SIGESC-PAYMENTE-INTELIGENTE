"""Security helper tests."""

from app.core.security import (
    generate_api_key,
    hash_api_key,
    hash_password,
    mask_secret,
    verify_password,
)


def test_password_hash_roundtrip():
    hashed = hash_password("correct-horse-battery")
    assert verify_password("correct-horse-battery", hashed)
    assert not verify_password("wrong", hashed)


def test_api_key_hashing():
    full, prefix, hashed = generate_api_key()
    assert full.startswith("zpi_")
    assert hash_api_key(full) == hashed
    assert prefix == full[:12]
    assert mask_secret(full).endswith(full[-4:])
