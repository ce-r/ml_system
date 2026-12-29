"""End-to-end local smoke test. Creates uniquely named synthetic test records."""
import asyncio
import json
import os
import secrets
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import asyncpg
import redis

BASE = os.getenv("TEST_API_URL", "http://127.0.0.1:8000")


def request(path, body=None, token=None, expected=200):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    data = None if body is None else json.dumps(body).encode()
    req = Request(BASE + path, data=data, headers=headers)
    try:
        with urlopen(req, timeout=90) as response:
            status, text = response.status, response.read()
    except HTTPError as exc:
        status, text = exc.code, exc.read()
    assert status == expected, f"{path}: expected {expected}, got {status}: {text[:300]!r}"
    return json.loads(text)


def register():
    name = "smoke_" + secrets.token_hex(8)
    password = secrets.token_hex(16)
    result = request("/api/v1/auth/register", dict(username=name, email=name + "@example.invalid", password=password))
    request("/api/v1/auth/login", dict(username=name, password="wrong-password"), expected=401)
    login = request("/api/v1/auth/login", dict(username=name, password=password))
    return result["user_id"], login["access_token"]


async def verify_storage(user_id):
    conn = await asyncpg.connect(os.environ["DATABASE_URL"])
    try:
        assert await conn.fetchval("SELECT password LIKE '$argon2id$%' FROM users WHERE id=$1", user_id)
        assert await conn.fetchval("SELECT count(*) FROM users WHERE left(password, 7)='hashed_'") == 0
    finally:
        await conn.close()


def main():
    assert request("/health")["status"] == "healthy"
    if os.getenv("TEST_LEGACY_LOGIN") == "1":
        legacy = request("/api/v1/auth/login", {"username": "ci_legacy_fixture", "password": "ci-test-password-not-a-secret"})
        assert legacy["access_token"]
    user_a, token_a = register()
    user_b, token_b = register()
    request("/api/v1/models", expected=401)
    request("/api/v1/models", token="invalid-token", expected=401)
    model = request("/api/v1/models/train", {
        "name": "smoke_test", "model_type": "classification", "dataset_id": "synthetic_test",
        "parameters": {"n_estimators": 5, "max_depth": 4},
    }, token_a)
    model_id = model["model_id"]
    model_path = f"/api/v1/models/{model_id}"
    data = {"data": [[0.1] * 10, [0.8] * 10]}

    # Verify metadata access and denial on both cold and warm prediction paths.
    assert request(model_path, token=token_a)["status"] == "completed"
    request(model_path, token=token_b, expected=404)
    request(model_path + "/predict", data, token_b, expected=404)
    first = request(model_path + "/predict", data, token_a)
    assert len(first["predictions"]) == 2
    assert request(model_path + "/predict", data, token_a) == first
    request(model_path + "/predict", data, token_b, expected=404)
    request(model_path + "/predict", {"data": [[1]]}, token_a, expected=422)
    assert model_id not in {m["id"] for m in request("/api/v1/models", token=token_b)["models"]}

    # Feature ownership and PostgreSQL fallback after cache removal.
    feature = "smoke_" + secrets.token_hex(8)
    path = "/api/v1/features/" + feature
    request("/api/v1/features/store", {"feature_set": feature, "features": {"value": 1}}, token_a)
    request(path, token=token_b, expected=404)
    request("/api/v1/features/store", {"feature_set": feature, "features": {"value": 2}}, token_b)
    assert request(path, token=token_b)["features"] == {"value": 2}
    client = redis.from_url(os.environ["REDIS_URL"])
    try:
        client.delete(f"features:v2:{user_a}:{feature}")
    finally:
        client.close()
    restored = request(path, token=token_a)
    assert restored["source"] == "database" and restored["features"] == {"value": 1}
    asyncio.run(verify_storage(user_a))
    print("PASS: registration, login, JWT, model ownership, prediction cache, feature ownership, database fallback, password storage")


if __name__ == "__main__":
    main()
