from fastapi import FastAPI, HTTPException, Depends, Header
from pydantic import BaseModel, ConfigDict, Field, field_validator
from typing import Optional, List, Dict, Any
import redis
import asyncpg
from datetime import datetime, timezone
import os
from pathlib import Path
import json
import hashlib
import math
import secrets
import jwt
import numpy as np
from sklearn.ensemble import RandomForestClassifier
import joblib
from functools import lru_cache
import io
from minio import Minio
from prometheus_client import Counter, Histogram, generate_latest
from fastapi.responses import Response
import asyncio
import logging
from security import hash_password, verify_password, legacy_password, create_token, decode_token

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI(title="ML Platform API", version="1.0.0")

# The API and interactive documentation are served from the same origin.
# Fail closed instead of silently using example credentials.
def required_env(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Missing required environment variable: {name}")
    return value


DATABASE_URL = required_env("DATABASE_URL")
REDIS_URL = required_env("REDIS_URL")
MINIO_ENDPOINT = required_env("MINIO_ENDPOINT")
MINIO_ACCESS_KEY = required_env("MINIO_ACCESS_KEY")
MINIO_SECRET_KEY = required_env("MINIO_SECRET_KEY")
JWT_SECRET = required_env("JWT_SECRET")
if len(JWT_SECRET.encode("utf-8")) < 32:
    raise RuntimeError("JWT_SECRET must be at least 32 bytes")

# Bound expensive password operations to avoid unbounded memory consumption.
password_jobs = asyncio.Semaphore(2)
DUMMY_PASSWORD_HASH = hash_password(secrets.token_hex(32))


async def password_work(func, *args):
    async with password_jobs:
        return await asyncio.to_thread(func, *args)


# Metrics
request_count = Counter('ml_platform_requests_total', 'Total requests', ['method', 'endpoint'])
request_duration = Histogram('ml_platform_request_duration_seconds', 'Request duration')
model_training_counter = Counter('ml_platform_model_training_total', 'Total model trainings')
prediction_counter = Counter('ml_platform_predictions_total', 'Total predictions')

# Initialize connections
redis_client = redis.from_url(REDIS_URL, decode_responses=True)

# MinIO client
minio_client = Minio(
    MINIO_ENDPOINT,
    access_key=MINIO_ACCESS_KEY,
    secret_key=MINIO_SECRET_KEY,
    secure=False
)

# Models
class UserCreate(BaseModel):
    username: str = Field(min_length=1, max_length=255)
    email: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=12, max_length=1024)

class UserLogin(BaseModel):
    username: str = Field(min_length=1, max_length=255)
    # Older accounts may have shorter passwords.
    password: str = Field(max_length=1024)

class ModelTrainRequest(BaseModel):
    model_config = ConfigDict(protected_namespaces=())
    name: str
    model_type: str
    dataset_id: str
    parameters: Dict[str, Any]

class PredictionRequest(BaseModel):
    data: List[List[float]] = Field(min_length=1, max_length=1000)

    @field_validator("data")
    @classmethod
    def validate_data(cls, rows):
        if any(len(row) != 10 or not all(math.isfinite(x) for x in row) for row in rows):
            raise ValueError("Each prediction row must contain 10 finite numbers")
        return rows

class HealthResponse(BaseModel):
    status: str
    timestamp: str
    services: Dict[str, str]

class FeatureStoreRequest(BaseModel):
    feature_set: str
    features: Dict[str, Any]

# Database initialization
async def init_db():
    conn = await asyncpg.connect(DATABASE_URL)
    try:
        await conn.execute('''
            CREATE TABLE IF NOT EXISTS users (
                id SERIAL PRIMARY KEY,
                username VARCHAR(255) UNIQUE NOT NULL,
                email VARCHAR(255) UNIQUE NOT NULL,
                password VARCHAR(255) NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        await conn.execute('''
            CREATE TABLE IF NOT EXISTS models (
                id SERIAL PRIMARY KEY,
                name VARCHAR(255) NOT NULL,
                model_type VARCHAR(100) NOT NULL,
                user_id INTEGER REFERENCES users(id),
                status VARCHAR(50) DEFAULT 'training',
                accuracy FLOAT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        await conn.execute('''
            CREATE TABLE IF NOT EXISTS predictions (
                id SERIAL PRIMARY KEY,
                model_id INTEGER REFERENCES models(id),
                user_id INTEGER REFERENCES users(id),
                input_data JSONB,
                prediction JSONB,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        await conn.execute(Path(__file__).with_name("storage.sql").read_text(encoding="utf-8"))
        await migrate_passwords(conn)
    finally:
        await conn.close()


async def migrate_passwords(conn):
    """Upgrade existing demo credentials without changing user IDs or passwords."""
    async with conn.transaction():
        rows = await conn.fetch("SELECT id, password FROM users WHERE left(password, 7) = 'hashed_' FOR UPDATE")
        for row in rows:
            upgraded = await password_work(hash_password, legacy_password(row["password"]))
            await conn.execute("UPDATE users SET password=$1 WHERE id=$2", upgraded, row["id"])
    if rows:
        logger.info("Upgraded %s legacy password records", len(rows))

@app.on_event("startup")
async def startup():
    app.state.db_pool = await asyncpg.create_pool(DATABASE_URL)
    await init_db()

    # Ensure MinIO buckets exist
    for bucket in ["models", "datasets", "features"]:
        if not minio_client.bucket_exists(bucket):
            minio_client.make_bucket(bucket)

    logger.info("ML Platform API started successfully")

@app.on_event("shutdown")
async def shutdown():
    await app.state.db_pool.close()
    logger.info("ML Platform API shutdown")

# Helper functions
async def get_current_user(authorization: Optional[str] = Header(None)):
    parts = authorization.split() if authorization else []
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise HTTPException(status_code=401, detail="Invalid authorization header")
    try:
        return decode_token(parts[1], JWT_SECRET)
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token")


async def owned_model(model_id: int, user_id: int):
    # Every model read or inference must pass this check before touching caches.
    async with app.state.db_pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, name, model_type AS type, accuracy, status FROM models WHERE id=$1 AND user_id=$2",
            model_id, user_id,
        )
    if row is None:
        raise HTTPException(status_code=404, detail="Model not found")
    return dict(row)


# Endpoints
@app.get("/health", response_model=HealthResponse)
async def health_check(response: Response):
    services = {
        "api": "up",
        "postgres": "unknown",
        "redis": "unknown",
        "minio": "unknown"
    }

    # Check PostgreSQL
    try:
        async with app.state.db_pool.acquire() as conn:
            await conn.fetchval("SELECT 1")
        services["postgres"] = "up"
    except:
        services["postgres"] = "down"

    # Check Redis
    try:
        redis_client.ping()
        services["redis"] = "up"
    except:
        services["redis"] = "down"

    # Check MinIO
    try:
        minio_client.list_buckets()
        services["minio"] = "up"
    except:
        services["minio"] = "down"

    healthy = all(s == "up" for s in services.values())
    if not healthy:
        response.status_code = 503
    return HealthResponse(
        status="healthy" if healthy else "degraded",
        timestamp=datetime.now(timezone.utc).isoformat(),
        services=services
    )

@app.get("/metrics")
async def metrics():
    return Response(content=generate_latest(), media_type="text/plain")

@app.post("/api/v1/auth/register")
async def register(user: UserCreate):
    request_count.labels(method="POST", endpoint="/api/v1/auth/register").inc()

    hashed_password = await password_work(hash_password, user.password)
    async with app.state.db_pool.acquire() as conn:
        try:
            result = await conn.fetchrow(
                "INSERT INTO users (username, email, password) VALUES ($1, $2, $3) RETURNING id",
                user.username, user.email, hashed_password
            )

            user_id = result["id"]
            return {"user_id": user_id, "access_token": create_token(user_id, JWT_SECRET)}
        except asyncpg.UniqueViolationError:
            raise HTTPException(status_code=400, detail="User already exists")

@app.post("/api/v1/auth/login")
async def login(user: UserLogin):
    request_count.labels(method="POST", endpoint="/api/v1/auth/login").inc()

    async with app.state.db_pool.acquire() as conn:
        result = await conn.fetchrow(
            "SELECT id, password FROM users WHERE username = $1",
            user.username
        )

    stored = result["password"] if result else DUMMY_PASSWORD_HASH
    valid = await password_work(verify_password, stored, user.password)
    if not result or not valid:
        raise HTTPException(status_code=401, detail="Invalid credentials")
    return {"access_token": create_token(result["id"], JWT_SECRET)}

@app.post("/api/v1/models/train")
async def train_model(request: ModelTrainRequest, user_id: int = Depends(get_current_user)):
    request_count.labels(method="POST", endpoint="/api/v1/models/train").inc()
    model_training_counter.inc()
    if request.model_type != "classification":
        raise HTTPException(status_code=422, detail="Only classification is supported")
    n_estimators = request.parameters.get("n_estimators", 100)
    max_depth = request.parameters.get("max_depth")
    if type(n_estimators) is not int or not 1 <= n_estimators <= 500:
        raise HTTPException(status_code=422, detail="n_estimators must be an integer from 1 to 500")
    if max_depth is not None and (type(max_depth) is not int or not 1 <= max_depth <= 64):
        raise HTTPException(status_code=422, detail="max_depth must be an integer from 1 to 64")

    async with app.state.db_pool.acquire() as conn:
        result = await conn.fetchrow(
            "INSERT INTO models (name, model_type, user_id) VALUES ($1, $2, $3) RETURNING id",
            request.name, request.model_type, user_id
        )

        model_id = result["id"]

        # Simulate model training (in production, this would be async)
        if request.model_type == "classification":
            model = RandomForestClassifier(
                n_estimators=n_estimators,
                max_depth=max_depth,
                random_state=42
            )

            # Dummy training data
            X = np.random.rand(1000, 10)
            y = np.random.randint(0, 2, 1000)
            model.fit(X, y)

            # Calculate dummy accuracy
            accuracy = model.score(X, y)

            # Save model to MinIO
            model_buffer = io.BytesIO()
            joblib.dump(model, model_buffer)
            model_buffer.seek(0)

            minio_client.put_object(
                "models",
                f"model_{model_id}.pkl",
                model_buffer,
                length=model_buffer.getbuffer().nbytes
            )

            # Update model status and accuracy
            await conn.execute(
                "UPDATE models SET status = 'completed', accuracy = $1 WHERE id = $2",
                accuracy, model_id
            )

            # Persist training metadata in PostgreSQL
            await conn.execute(
                "INSERT INTO training_logs (model_id,user_id,parameters,accuracy,dataset_id) VALUES ($1,$2,$3,$4,$5)",
                model_id, user_id, json.dumps(request.parameters), float(accuracy), request.dataset_id
            )

        return {"model_id": model_id, "status": "training_started"}

@app.get("/api/v1/models/{model_id}")
async def get_model(model_id: int, user_id: int = Depends(get_current_user)):
    request_count.labels(method="GET", endpoint="/api/v1/models/{model_id}").inc()

    return await owned_model(model_id, user_id)


@lru_cache(maxsize=16)
def load_model(model_id: int):
    logger.info("Loading model %s from object storage", model_id)
    response = minio_client.get_object("models", f"model_{model_id}.pkl")
    try:
        return joblib.load(io.BytesIO(response.read()))
    finally:
        response.close()
        response.release_conn()

@app.post("/api/v1/models/{model_id}/predict")
async def predict(model_id: int, request: PredictionRequest, user_id: int = Depends(get_current_user)):
    request_count.labels(method="POST", endpoint="/api/v1/models/{model_id}/predict").inc()
    prediction_counter.inc()

    info = await owned_model(model_id, user_id)
    if info["status"] != "completed":
        raise HTTPException(status_code=409, detail="Model not ready")

    # Stable, user-scoped keys; models are immutable once trained.
    digest = hashlib.sha256(json.dumps(request.data, separators=(",", ":"), allow_nan=False).encode()).hexdigest()
    cache_key = f"prediction:v2:{user_id}:{model_id}:{digest}"
    cached_prediction = redis_client.get(cache_key)
    if cached_prediction:
        return json.loads(cached_prediction)

    # Load model from MinIO
    try:
        model = load_model(model_id)

        # Make predictions
        predictions = model.predict(request.data)
        prediction_proba = model.predict_proba(request.data).tolist()

        result = {
            "predictions": predictions.tolist(),
            "probabilities": prediction_proba
        }

        # Store before exposing the result in the cache.
        async with app.state.db_pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO predictions (model_id, user_id, input_data, prediction) VALUES ($1, $2, $3, $4)",
                model_id, user_id, json.dumps(request.data), json.dumps(result)
            )

        redis_client.setex(cache_key, 300, json.dumps(result))
        return result
    except Exception:
        logger.exception("Prediction failed")
        raise HTTPException(status_code=500, detail="Prediction failed")

@app.get("/api/v1/models")
async def list_models(user_id: int = Depends(get_current_user)):
    request_count.labels(method="GET", endpoint="/api/v1/models").inc()

    async with app.state.db_pool.acquire() as conn:
        results = await conn.fetch(
            "SELECT * FROM models WHERE user_id = $1 ORDER BY created_at DESC",
            user_id
        )

        return {"models": [dict(r) for r in results]}

@app.post("/api/v1/features/store")
async def store_features(request: FeatureStoreRequest, user_id: int = Depends(get_current_user)):
    request_count.labels(method="POST", endpoint="/api/v1/features/store").inc()
    payload = json.dumps(request.features)
    async with app.state.db_pool.acquire() as conn:
        await conn.execute("INSERT INTO feature_sets (user_id,feature_set,features) VALUES ($1,$2,$3)", user_id, request.feature_set, payload)
    redis_client.setex(f"features:v2:{user_id}:{request.feature_set}", 86400, payload)
    return {"status": "stored", "feature_set": request.feature_set}

@app.get("/api/v1/features/{feature_set}")
async def get_features(feature_set: str, user_id: int = Depends(get_current_user)):
    request_count.labels(method="GET", endpoint="/api/v1/features/{feature_set}").inc()
    key = f"features:v2:{user_id}:{feature_set}"
    cached = redis_client.get(key)
    if cached is not None:
        return {"feature_set": feature_set, "features": json.loads(cached), "source": "cache"}
    async with app.state.db_pool.acquire() as conn:
        payload = await conn.fetchval("SELECT features FROM feature_sets WHERE user_id=$1 AND feature_set=$2 ORDER BY id DESC LIMIT 1", user_id, feature_set)
    if payload is None:
        raise HTTPException(status_code=404, detail="Feature set not found")
    redis_client.setex(key, 86400, payload)
    return {"feature_set": feature_set, "features": json.loads(payload), "source": "database"}

@app.get("/")
async def root():
    return {
        "message": "ML Platform Enterprise API",
        "version": "1.0.0",
        "docs": "/docs",
        "health": "/health",
        "metrics": "/metrics"
    }

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
