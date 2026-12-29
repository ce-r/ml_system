# ML System — Compact Platform Refactoring

> Historical milestone report (December 28, 2026). For the current deployment and security behavior, see [README.md](README.md). The figures below predate security hardening.

**Branch:** `refactor/compact-platform`  
**Milestone:** Local platform consolidation and inference optimization  
**Validation date:** December 28, 2026

## Objective

Refactor the original enterprise-oriented ML system into a smaller, reproducible, efficient local platform without discarding the original infrastructure experiments. The aim is to reduce operational overhead and duplicate code, preserve the existing training and inference interfaces, and establish a measured baseline for future MLOps engineering.

The original system remains available through its legacy deployment scripts and Git history. This milestone is a working local prototype, not a claim of production readiness.

## Architecture

| Responsibility | Original local architecture | Refactored local architecture |
|---|---|---|
| Deployment | Bash-generated configuration, Docker Compose, Minikube/Kubernetes, Terraform and Ansible | Standalone Docker Compose configuration |
| API | FastAPI | FastAPI with an in-process model cache |
| Persistent metadata | PostgreSQL and MongoDB | PostgreSQL, including JSONB training and feature metadata |
| Fast-access cache | Redis | Redis |
| Model artifacts and object storage | MinIO | MinIO built from a pinned source release |
| Additional infrastructure | Kafka, Vault, Prometheus, Grafana and advanced Redis topology in legacy deployment scripts | Preserved in the original scripts, not required for the compact local deployment |

The tested compact deployment first contained five containers, and now contains four:

```mermaid
flowchart TD
    Client --> API["FastAPI + in-memory model cache"]
    API --> PG["PostgreSQL: users, models, training logs, predictions, feature history"]
    API --> Redis["Redis: prediction and feature caches, session entries"]
    API --> MinIO["MinIO: model artifacts and object storage"]
```

## Refactoring completed

| Change | Purpose | Outcome |
|---|---|---|
| Created a separate refactoring branch | Keep the original implementation as a baseline and make changes reversible | Original branch and legacy scripts preserved |
| Added `compose.yaml` | Decouple ordinary local development from the large bootstrap scripts and multiple orchestration layers | A single Compose command starts the compact platform |
| Added `.gitignore`; removed tracked setup logs and Python bytecode | Prevent generated artifacts and local configuration from polluting version control | The local `.env` file is ignored; generated artifacts removed from tracked files |
| Generated local environment credentials | Replace hardcoded defaults in the active Compose configuration | Service credentials and JWT secret supplied through environment variables; API exposed only on the local loopback interface |
| Added a MinIO Dockerfile | Handle the removal of the upstream prebuilt community image while preserving the existing object-store API | Locally built image pinned to source release `RELEASE.2025-10-15T17-29-55Z` |
| Corrected seven SQL statements | Restore valid asyncpg positional parameters without interpolating values into SQL | Registration, training, listing, retrieval and prediction writes use proper `$1`, `$2`, etc. placeholders |
| Added an LRU model cache | Avoid repeated object downloads and model deserialization | The loaded model is reused for subsequent requests for the same model ID; MinIO connections are closed and released |
| Added `storage.sql` and initialized the schema at API startup | Provide persistent training logs and versioned feature snapshots in PostgreSQL | Two tables and a feature lookup index are available on the consolidated deployment |
| Migrated and reconciled MongoDB data | Preserve unique training metadata while removing duplicate prediction logging | All 62 existing prediction records matched by model/user, inputs, labels and probabilities; one training log was migrated; there were no existing feature records to migrate |
| Reimplemented feature storage using PostgreSQL JSONB and Redis | Keep fast feature reads while providing a single persistent data store | Structured features are persisted as snapshots and the latest is retrieved from the cache or database |
| Removed MongoDB client, health check, dependency and Compose service | Eliminate duplicated data storage, dependencies, and runtime resource requirements | Four services are running; the former MongoDB container is stopped but retained, including its data volume |
| Recorded inference benchmark measurements | Make performance improvements measurable rather than anecdotal | 120 raw end-to-end latency measurements stored under `benchmarks/` |

The final database consolidation commit changed four files with 24 insertions and 89 deletions (net reduction of 65 lines). This does not imply that the entire repository is 65 lines shorter: other refactoring commits added Compose configuration, a Dockerfile and benchmark data.

## How inference caching works

The original prediction endpoint already used Redis to cache prediction results. On every result-cache miss, it fetched the serialized model from MinIO, deserialized it using joblib, and computed the prediction.

The revised endpoint introduces a second cache:

```python
@lru_cache(maxsize=16)
def load_model(model_id: int):
    logger.info("Loading model %s from object storage", model_id)
    response = minio_client.get_object("models", f"model_{model_id}.pkl")
    try:
        return joblib.load(io.BytesIO(response.read()))
    finally:
        response.close()
        response.release_conn()
```

| Cache | What it holds | Benefit |
|---|---|---|
| Redis result cache | Predictions for an input and model | Repeated inputs avoid inference |
| In-process LRU cache | Deserialized model objects | New inputs for an already-loaded model avoid object retrieval and deserialization |

The first request for a model loads it from storage. Later requests can use the same Python object, without changing model weights or the prediction algorithm. The optimized benchmark recorded one model load for the tested model. The cache capacity of 16 is a provisional object-count limit, not a byte-level memory bound. Each API process has its own cache.

## Measured performance

### Inference latency (milliseconds)

Each condition contains 30 sequential end-to-end HTTP requests. The four conditions together comprise the 120 raw observations in [benchmarks/model_cache_latency.csv](benchmarks/model_cache_latency.csv).

| Condition | Mean before | Mean after | P50 before | P50 after | P95 before | P95 after | Max before | Max after |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Prediction cache miss | 51.512 | 9.977 | 12.879 | 8.600 | 25.119 | 12.450 | 1162.095 | 43.426 |
| Prediction cache hit | 2.164 | 1.952 | 2.030 | 1.906 | 3.960 | 2.545 | 4.501 | 3.890 |

For prediction-cache misses:

- Mean latency decreased **80.6%**.
- P50 latency decreased **33.2%**.
- P95 latency decreased **50.4%**.

The initial cache-miss sample contains a 1,162 ms observation; removing only that observation for sensitivity analysis gives approximately 13.22 ms mean for the remaining 29 requests. The median and P95 are therefore more useful evidence than the raw mean alone. P50 and P95 use the nearest-rank convention in the terminal summary.

The same original input batch returned identical labels and probabilities after adding the LRU cache: labels `[1, 0]`, probabilities `[[0.2, 0.8], [0.5, 0.5]]`. This is a functional regression check, not a proof of numerical equivalence for every possible input.

### Memory footprint (MiB)

Docker container-memory snapshots taken immediately before and after removing MongoDB:

| Service | Before database consolidation | After database consolidation |
|---|---:|---:|
| FastAPI | 109.00 | 101.70 |
| PostgreSQL | 54.78 | 55.29 |
| Redis | 6.613 | 6.629 |
| MinIO | 93.92 | 94.21 |
| MongoDB | 169.60 | Stopped |
| **Total** | **433.913** | **257.829** |

The aggregate measured decrease is **176.084 MiB (40.6%)**. The earlier initial five-service snapshot was 410.945 MiB; compared with that earlier snapshot, the final value is approximately 37.3% lower.

These are point-in-time observations of running containers, not controlled steady-state memory or CPU benchmarks. Do not interpret them as peak memory, sustained CPU savings, or total Docker Desktop/host memory usage.

### Benchmark limitations

- Sequential local requests used a small random forest and synthetic data, not a production model or concurrent workload.
- Different previously unseen inputs were used to generate result-cache misses before and after the change.
- Startup effects, database state, and machine scheduling were not controlled across independently repeated trials.
- The inference benchmark preceded database consolidation; it isolates the model-cache change imperfectly and does not quantify the consolidation's separate latency effect.
- The reported 98% model accuracy is training-set accuracy on randomly generated data, not out-of-sample predictive performance.

## Data integrity and functional verification

The following tests passed during the milestone:

- Health check for FastAPI, PostgreSQL, Redis, and MinIO after stopping MongoDB.
- User registration and authenticated requests.
- Random forest training, model status/metadata retrieval and prediction.
- Identical predictions on the original test input before and after model caching.
- Reconciled 62 MongoDB and PostgreSQL prediction records, including their input and output values.
- Migrated and verified one historical training log.
- Feature storage followed by deletion of the specific test cache key and retrieval from PostgreSQL, returning the original value.
- Training a second model and making an authenticated prediction using the consolidated implementation.
- Confirmation that the MongoDB container could be stopped while the four-service health check remained healthy.

MongoDB's old container and volume were retained for rollback. Do not delete them until the migration is accepted and any needed backups are secured.

## Local setup (Windows PowerShell)

Docker Desktop must be running with its Linux engine available. Execute each command as a separate single-line PowerShell command, from the repository root on the refactoring branch.

Create a fresh local environment file only if one does not already exist:

```powershell
if (-not (Test-Path .env)) { $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create(); @("PG_PASSWORD","REDIS_PASSWORD","MINIO_SECRET_KEY","JWT_SECRET") | ForEach-Object { $bytes = New-Object byte[] 32; $rng.GetBytes($bytes); "$_=$(-join ($bytes | ForEach-Object { $_.ToString('x2') }))" } | Set-Content .env -Encoding ASCII; $rng.Dispose() }
```

Do not regenerate an existing environment file for databases that already contain data. Do not commit it.

Validate and start the environment:

```powershell
docker compose config --quiet
```

```powershell
docker compose up -d --build
```

The first build compiles MinIO from its pinned upstream source; later builds reuse Docker image layers where possible.

Verify the deployment:

```powershell
docker compose ps
```

```powershell
Invoke-RestMethod http://localhost:8008/health | ConvertTo-Json -Depth 10
```

```powershell
docker stats --no-stream
```

API documentation: http://localhost:8008/docs

Rebuild only the application after a source change:

```powershell
docker compose up -d --build --no-deps api
```

Stop the active Compose services without deleting their data volumes:

```powershell
docker compose stop
```

Avoid `docker compose down -v`, global prune operations, or removing the old MongoDB volume during migration validation.

## Key repository files

| File | Purpose |
|---|---|
| `compose.yaml` | Standalone four-service local deployment |
| `infrastructure/minio/Dockerfile` | Source-based, pinned MinIO build |
| `ml-platform-enterprise-local/services/ml-platform/app.py` | API, authentication, training, inference and metadata access |
| `ml-platform-enterprise-local/services/ml-platform/requirements.txt` | Application dependencies, without MongoDB's Motor/PyMongo clients |
| `ml-platform-enterprise-local/services/ml-platform/storage.sql` | PostgreSQL training-log and feature-history tables and index |
| `benchmarks/model_cache_latency.csv` | 120 before/after inference measurements |
| `.gitignore` | Excludes local environment secrets and generated artifacts |
| `basic-production-grade-ml-system.sh`, `run-enterprise-ml-platform-local.sh` | Preserved legacy infrastructure experiments |

## Remaining work

This milestone deliberately excludes:

1. **Real dataset-driven training:** the existing API still trains on generated data and does not use the requested dataset for actual model fitting. Introduce real dataset storage, provenance, appropriate validation and independent test sets.
2. **Security hardening:** replace placeholder password hashing, enforce per-user model ownership before cache and artifact access, validate credentials and tighten configuration. The API should remain local until addressed.
3. **Asynchronous training and concurrency:** move long-running training into separate workers, avoid blocking network and CPU operations in asynchronous API endpoints, and use transactions and reliable failure states.
4. **Reliable cache and logging semantics:** replace process-dependent prediction cache hashes with deterministic versioned keys, define model cache invalidation and memory budgets, address feature cache consistency under concurrent writes, and decide whether cache-hit predictions belong in persistent audit logs.
5. **Production object storage:** MinIO Community Edition's upstream repository was archived; a pinned source build enables local continuity, not ongoing security maintenance. Evaluate a maintained S3-compatible backend before wider deployment.
6. **Infrastructure source consolidation:** legacy generator scripts and README material remain; the active local configuration is separate, but duplication across the full repository is not completely eliminated.
7. **Integration and load testing:** convert manual smoke tests into repeatable automated tests; test cache behavior, throughput, cold/warm latency distributions, resource use, and failure recovery under controlled concurrent workloads.
8. **Enterprise extensions:** reintroduce and validate Kubernetes, monitoring, backup/restore, streaming, and security components only for workloads that require them.

## Conclusion

The initial refactoring milestone established a functioning compact MLOps deployment and a reproducible record of its preliminary performance improvements. It separates routine development from enterprise infrastructure experimentation, eliminates redundant storage from the active platform, and reduces repeated inference-path work without changing the tested model's outputs.

The improvement is measured in engineering terms: lower observed median and P95 inference latency, a smaller container footprint, fewer active runtime dependencies, preserved existing metadata, and a simpler local deployment. Production hardening and meaningful machine learning evaluation are distinct future milestones.
