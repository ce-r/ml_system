# ML System — MLOps platform

A compact ML platform for experimenting with model training, inference,
metadata, feature storage, caching and monitoring. Two deployment paths share
the same hardened API, models, schema and Dockerfiles:

- **Docker Compose** for rapid local development.
- **Terraform + Ansible + Kubernetes (Minikube)** for infrastructure-as-code
  provisioning, deployment orchestration and Kubernetes operation.

Minikube is a separate local environment; see the
[integrated infrastructure guide](ml-platform-enterprise-local/infrastructure/README.md).
The original Compose data and credentials are not changed by Kubernetes.

## Architecture

| Service | Responsibility |
| --- | --- |
| FastAPI | Authentication, training and inference API; health and metrics |
| PostgreSQL | Users, models, training logs, predictions and feature history |
| Redis | Short-lived prediction results and feature cache |
| MinIO | Serialized model artifacts |

The API binds to `127.0.0.1:8008`; the databases and object store are internal
to Compose. PostgreSQL and MinIO use persistent named volumes.
Models are cached in-process (up to 16 objects per API worker), with a separate
user-scoped Redis result cache. The API queries PostgreSQL to enforce ownership checks before
model metadata or prediction cache access.

## Start on Windows (PowerShell 5.1)

Run from the repository root with Docker Desktop's Linux engine running.
Create credentials **only if .env does not already exist**:

```powershell
if (-not (Test-Path .env)) { $rng = [System.Security.Cryptography.RandomNumberGenerator]::Create(); @("PG_PASSWORD","REDIS_PASSWORD","MINIO_SECRET_KEY","JWT_SECRET") | ForEach-Object { $bytes = New-Object byte[] 32; $rng.GetBytes($bytes); "$_=$(-join ($bytes | ForEach-Object { $_.ToString('x2') }))" } | Set-Content .env -Encoding ASCII; $rng.Dispose() }
```

Use the existing .env when upgrading a deployment that has data.
Never commit this file. Generated hex values avoid URI-escaping problems.

```powershell
docker compose config --quiet
```

```powershell
docker compose up -d --build --wait --wait-timeout 180
```

```powershell
Invoke-RestMethod http://localhost:8008/health | ConvertTo-Json -Depth 5
```

Open http://localhost:8008/docs for interactive API documentation.
New accounts require passwords of at least 12 characters. Existing
accounts retain their original password after the in-place upgrade.
Sign in again after upgrading because old JWTs do not have the new issuer
and audience claims.

## Deploy on Kubernetes (Minikube)

Run this from WSL with the documented prerequisites and an existing running
Minikube profile:

```bash
ansible-playbook -i ml-platform-enterprise-local/infrastructure/ansible/inventory.yml ml-platform-enterprise-local/infrastructure/ansible/playbook.yml -e run_smoke_tests=true
```

Terraform manages namespace and persistent claims, Ansible coordinates the
workflow, and Kubernetes runs the application. Prometheus and Grafana are
optional. [Full setup and verification](ml-platform-enterprise-local/infrastructure/README.md).

## Test (Compose)

```powershell
docker compose exec -T api python -m unittest discover -s tests -p 'test_*.py' -v
```

```powershell
docker compose exec -T api python tests/smoke_test.py
```

The smoke test creates uniquely named synthetic users, a model and feature sets
in the current database. It tests login, token validation, model ownership
before cache access, repeated predictions, feature isolation, PostgreSQL
fallback and password storage. GitHub Actions runs the same checks in an
isolated disposable Compose project. A separate Minikube CI job exercises the
integrated Terraform/Ansible/Kubernetes path.

```powershell
docker compose stop
```

Do not use `docker compose down -v` on a deployment with data you need.
The original MongoDB container/volume, if still present, is not required by
this deployment and is intentionally not deleted by the upgrade.

## Upgrade safety

Before upgrading an existing database, make a private PostgreSQL backup.
At the next API startup, old demo password records are converted to salted
Argon2id hashes in a transaction, preserving account IDs and credentials.
Old API versions cannot authenticate these migrated rows. A backup made
before migration can contain recoverable old passwords; protect it and
discard it safely when rollback is no longer needed. Change any weak or
reused passwords before relying on this system outside a local experiment.

Configuration now requires explicit database, Redis, MinIO and JWT secrets.
The signing secret must be at least 32 bytes. JWTs require expiration, issuer,
audience and a valid user identity. Model and feature access is scoped to the
authenticated user. The same-origin API no longer opens unrestricted CORS.

## Benchmarks and development history

- [Initial refactoring report](README_REFACTOR.md)
- [Raw latency measurements](benchmarks/model_cache_latency.csv)
- [Initial merged baseline / legacy infrastructure](https://github.com/ce-r/ml_system/tree/2517ac0dcd6b0f3bedd3b954519660af5ae5c227)

The benchmark reported a 33.2% median and 50.4% P95 latency decrease for
prediction-result-cache misses and a 40.6% decrease in the observed aggregate
container memory snapshot after database consolidation. These are historical
measurements, not verified performance figures for the security-hardened
version. Ownership checks add database work and should be rebenchmarked.

## Scope and limitations

This is a **local development and infrastructure-as-code template**, not an
internet-facing production service. Training still uses randomly generated 10-feature data and reports
training accuracy, not independent validation. The API accepts classification
training only. Model artifacts must come from this trusted deployment:
joblib/pickle artifacts must never be loaded from untrusted sources.
The pinned MinIO source build is retained for compatibility; a maintained
artifact store, dependency vulnerability review, TLS/reverse proxy, rate
limits, account lifecycle, backup/restore drills, worker-based training and
concurrent load tests remain required for production deployment.
