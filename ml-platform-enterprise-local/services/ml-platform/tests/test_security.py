"""Unit tests: password storage, JWT validation and pre-cache authorization."""
import os
import json
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import jwt
from fastapi import HTTPException
from pydantic import ValidationError

for name, value in {
    "DATABASE_URL": "postgresql://test:test@localhost/test",
    "REDIS_URL": "redis://localhost",
    "MINIO_ENDPOINT": "localhost:9000",
    "MINIO_ACCESS_KEY": "testing",
    "MINIO_SECRET_KEY": "not-a-real-secret",
    "JWT_SECRET": "unit-test-not-a-deployment-secret-123456789",
}.items():
    os.environ.setdefault(name, value)

import app
from security import AUDIENCE, ISSUER, create_token, decode_token, hash_password, verify_password

SECRET = "unit-test-only-signing-secret-012345678901"


class SecurityTests(unittest.TestCase):
    def test_passwords_are_salted_and_verified(self):
        password = "test-password-only"
        a, b = hash_password(password), hash_password(password)
        self.assertTrue(a.startswith("$argon2id$"))
        self.assertNotEqual(a, b)
        self.assertNotIn(password, a)
        self.assertTrue(verify_password(a, password))
        self.assertFalse(verify_password(a, "wrong"))
        self.assertFalse(verify_password("hashed_" + password, password))

    def test_jwt_valid_wrong_secret_and_invalid_claim(self):
        token = create_token(7, SECRET)
        self.assertEqual(decode_token(token, SECRET), 7)
        with self.assertRaises(jwt.InvalidTokenError):
            decode_token(token, SECRET + "wrong")
        now = datetime.now(timezone.utc)
        claims = dict(user_id=7, iat=now, exp=now + timedelta(minutes=5), iss=ISSUER, aud=AUDIENCE)
        for overrides in ({"user_id": True}, {"aud": "wrong"}, {"iss": "wrong"},
                          {"exp": now - timedelta(seconds=1)}):
            with self.subTest(overrides=overrides), self.assertRaises(jwt.InvalidTokenError):
                decode_token(jwt.encode(claims | overrides, SECRET, algorithm="HS256"), SECRET)

    def test_jwt_without_required_claim_rejected(self):
        token = jwt.encode({"user_id": 7}, SECRET, algorithm="HS256")
        with self.assertRaises(jwt.InvalidTokenError):
            decode_token(token, SECRET)


class AsyncSecurityTests(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_migration_preserves_identity(self):
        conn = MagicMock()
        conn.transaction.return_value.__aenter__ = AsyncMock()
        conn.transaction.return_value.__aexit__ = AsyncMock(return_value=False)
        conn.fetch = AsyncMock(return_value=[{"id": 42, "password": "hashed_fixture-password"}])
        conn.execute = AsyncMock()
        await app.migrate_passwords(conn)
        sql, hashed, uid = conn.execute.await_args.args
        self.assertIn("UPDATE users", sql)
        self.assertTrue(verify_password(hashed, "fixture-password"))
        self.assertEqual(uid, 42)
        conn.fetch.return_value = []
        conn.execute.reset_mock()
        await app.migrate_passwords(conn)
        conn.execute.assert_not_awaited()

    async def test_authorized_cache_hit_preserves_result(self):
        info = {"id": 12, "name": "fixture", "type": "classification", "accuracy": 0.8, "status": "completed"}
        result = {"predictions": [1], "probabilities": [[0.2, 0.8]]}
        check = AsyncMock(return_value=info)
        request = app.PredictionRequest(data=[[0.0] * 10])
        with patch.object(app, "owned_model", check), patch.object(app.redis_client, "get", return_value=json.dumps(result)) as cache, patch.object(app, "load_model") as load:
            self.assertEqual(await app.predict(12, request, user_id=7), result)
            check.assert_awaited_once_with(12, 7)
            self.assertTrue(cache.call_args.args[0].startswith("prediction:v2:7:12:"))
            load.assert_not_called()

    async def test_invalid_prediction_shape(self):
        for data in ([], [[0.0]], [[float("nan")] * 10]):
            with self.assertRaises(ValidationError):
                app.PredictionRequest(data=data)

    async def test_cross_user_request_cannot_access_cache_or_artifact(self):
        conn = MagicMock()
        conn.fetchrow = AsyncMock(return_value=None)
        pool = MagicMock()
        pool.acquire.return_value.__aenter__ = AsyncMock(return_value=conn)
        pool.acquire.return_value.__aexit__ = AsyncMock(return_value=False)
        with patch.object(app.app.state, "db_pool", pool, create=True), \
             patch.object(app.redis_client, "get") as cache, patch.object(app, "load_model") as load:
            for call in (
                app.get_model(12, user_id=99),
                app.predict(12, app.PredictionRequest(data=[[0.0] * 10]), user_id=99),
            ):
                with self.assertRaises(HTTPException) as result:
                    await call
                self.assertEqual(result.exception.status_code, 404)
            cache.assert_not_called()
            load.assert_not_called()
            conn.fetchrow.assert_awaited_with(unittest.mock.ANY, 12, 99)


if __name__ == "__main__":
    unittest.main()
