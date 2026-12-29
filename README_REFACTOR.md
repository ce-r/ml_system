# ML System — Refactoring and Validation Report

**Completed:** December 28, 2026
**Validated merge:** [6c70f02 — PR #3](https://github.com/ce-r/ml_system/commit/6c70f025dfaf9a25c99c0acc5c91b655b3cd1837)
**Scope:** Inference efficiency, storage consolidation, security, infrastructure as code and automated validation.

For installation instructions, see [README.md](README.md). For Terraform, Kubernetes and Ansible deployment instructions, see the [integrated infrastructure guide](ml-platform-enterprise-local/infrastructure/README.md). This report documents the engineering changes, their rationale, evidence and remaining limitations. It supersedes the [initial milestone report](https://github.com/ce-r/ml_system/blob/2517ac0dcd6b0f3bedd3b954519660af5ae5c227/README_REFACTOR.md).

## 1. Objectives and outcomes

| Objective | Implementation | Outcome |
| --- | --- | --- |
| Reduce inference overhead | Cache deserialized model objects in the API process, in addition to caching prediction results in Redis | Avoid repeated network reads and deserialization when a loaded model serves new inputs |
| Eliminate redundant persistence | Consolidate training logs, predictions and feature history in PostgreSQL | Remove MongoDB from the active stack without losing the verified records |
| Simplify development | Provide a standalone four-service Docker Compose deployment | Fast, repeatable local development |
| Harden authentication and authorization | Argon2id, signed JWTs with required claims and ownership checks against PostgreSQL | Authenticate users and prevent unauthorized model or cache access through the API |
| Preserve the enterprise architecture | Integrate Terraform, Ansible and Kubernetes (Minikube) with the same API and Dockerfiles | Maintain a separate infrastructure-as-code deployment path |
| Improve observability and validation | Optional Prometheus/Grafana and two automated GitHub Actions pipelines | Verify both deployment paths, including real Minikube integration |
| Remove maintenance duplication | Retire monolithic generator scripts and stale configurations; retain them in Git history | One application implementation and two coordinated deployment paths |

## 2. Final architecture

The local and Kubernetes deployments use the same application source, Dockerfiles, security logic and database schema. Their live databases, credentials, caches and artifacts are intentionally independent.

```mermaid
flowchart TD
    S["Shared API source + Dockerfiles"] --> C["Docker Compose: local development"]
    S --> A["Ansible: build, provision, deploy, validate"]
    A --> T["Terraform: namespace + persistent volume claims"]
    T --> K["Kubernetes / Minikube: workload orchestration"]
    A --> K
    C --> L["FastAPI + PostgreSQL + Redis + MinIO"]
    K --> E["FastAPI + PostgreSQL + Redis + MinIO"]
    E -. optional .-> M["Prometheus + Grafana"]
    CI["GitHub Actions"] --> C
    CI --> A
```

| Component | Final responsibility |
| --- | --- |
| Docker | Build the application and pinned MinIO image |
| Docker Compose | Run four local development services; API accessible on loopback port 8008 |
| Terraform | Provision a dedicated Kubernetes namespace and persistent volume claims; maintain separate Terraform state |
| Ansible | Verify prerequisites, initialize and apply Terraform, create or reuse credentials, build and load images, deploy workloads and run tests |
| Kubernetes / Minikube | Schedule workloads, provide service discovery, readiness checks and persistent storage integration; API accessible via port-forward on 8009 |
| FastAPI | JWT authentication, model/feature access, training, inference, health and metrics |
| PostgreSQL | Durable user, model, training-log, prediction and feature-history data |
| Redis | Short-lived prediction-result and feature caching |
| MinIO | Serialized model artifacts and object storage |
| Prometheus and Grafana | Optional metrics collection and visualization in the Kubernetes deployment |
| GitHub Actions | Independent Compose and Minikube integration pipelines |

Terraform and Ansible have non-overlapping ownership: Terraform provisions the namespace and persistent claims; Ansible applies the application/service manifests and coordinates the deployment. Ansible also generates Kubernetes credentials outside Terraform state and does not replace an existing credential Secret. The original Kafka, Vault, ingress and advanced Redis experiments remain recoverable in Git history, but are not deployed as part of this refactoring.

## 3. Changes by milestone

### A. Compact platform and inference optimization

- Added a root Compose configuration, local-secret handling and a pinned-source MinIO build.
- Corrected seven SQL statements containing escaped asyncpg parameter placeholders.
- Added a bounded, in-process LRU cache of up to 16 loaded model objects; closed and released MinIO response connections.
- Preserved the existing Redis result cache. The LRU cache serves new inputs for previously loaded models; Redis serves repeated prediction inputs without running inference again.
- Consolidated durable metadata in PostgreSQL using JSONB, a training-log table and feature-history table/index; removed redundant MongoDB writes, service and client libraries.
- Reconciled 62 historical prediction records across both databases and migrated one training log. MongoDB had no existing feature records to migrate.
- Verified feature retrieval from PostgreSQL after deleting the corresponding test Redis cache entry.
- Removed tracked bytecode and setup logs, ignored environment files and recorded 120 raw latency samples.

### B. Authentication, ownership and deployment hygiene

- Replaced the demonstration password format with salted Argon2id hashes (19 MiB memory, two iterations, parallelism one). At API startup existing demonstration-format records are upgraded transactionally while retaining account IDs and passwords.
- Implemented signed HS256 JWT validation with required positive integer user identity, issued-at time, expiration, issuer and audience. Existing legacy tokens require a new login.
- Added a PostgreSQL ownership check **before** accessing a model, its cache or object storage. Unauthorized model access is rejected; feature sets remain user-scoped.
- Replaced process-specific prediction hashes with deterministic SHA-256 keys prefixed with cache version, authenticated user and model ID. Persisted new prediction results before making them available in Redis.
- Required explicit configuration secrets, bounded password work and removed unrestricted CORS and unused dependencies.
- Added seven security unit tests and an end-to-end smoke test covering registration, login, JWT validation, cross-user denial, prediction caching, feature isolation, database fallback and password storage.
- Untracked generated Terraform state files without deleting local state and retired redundant monolithic deployment generators.

### C. Integrated infrastructure as code

- Preserved **Terraform, Kubernetes and Ansible as active project components**, replacing their stale configurations with a coordinated Minikube workflow.
- Terraform uses a pinned Kubernetes provider, a separate module/workspace and lifecycle guards on the namespace and two persistent volume claims. Old Compose volumes and Terraform state are not reused or destroyed.
- Ansible uses an explicitly selected running Minikube profile, generates a credential Secret only when absent, refuses to regenerate credentials if existing storage may contain data, builds the shared Dockerfiles, assigns content-based image tags and loads images into Minikube without a separate registry.
- Kubernetes uses internal services, readiness/startup probes and resource requests. PostgreSQL and MinIO use persistent claims; Redis is a bounded disposable cache. The API uses a single replica with a Recreate strategy pending concurrent-startup validation.
- Restored Prometheus and Grafana as an optional monitoring profile, including Prometheus scraping the API metrics and a provisioned Grafana data source.
- Added a second GitHub Actions workflow that validates Terraform and Ansible, starts disposable Minikube, deploys the integrated platform, runs security and workflow tests and verifies monitoring.

## 4. Quantitative results

### Inference measurements — initial optimization milestone

Each condition contains 30 sequential end-to-end HTTP requests. The [benchmark CSV](benchmarks/model_cache_latency.csv) contains all 120 observations. Times are milliseconds.

| Condition | Mean before | Mean after | P50 before | P50 after | P95 before | P95 after | Max before | Max after |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Prediction cache miss | 51.512 | 9.977 | 12.879 | 8.600 | 25.119 | 12.450 | 1162.095 | 43.426 |
| Prediction cache hit | 2.164 | 1.952 | 2.030 | 1.906 | 3.960 | 2.545 | 4.501 | 3.890 |

For prediction-cache misses, mean latency fell **80.6%**, median latency fell **33.2%**, and P95 latency fell **50.4%**. The initial mean is dominated by a 1,162 ms observation: excluding only that observation gives a before mean of approximately 13.22 ms. Median/P95 are better descriptive evidence than the raw mean alone. The same test batch returned identical predicted labels and probabilities after adding model caching.

### Container memory — initial database-consolidation milestone

| Service | Before consolidation (MiB) | After consolidation (MiB) |
| --- | ---: | ---: |
| FastAPI | 109.00 | 101.70 |
| PostgreSQL | 54.78 | 55.29 |
| Redis | 6.613 | 6.629 |
| MinIO | 93.92 | 94.21 |
| MongoDB | 169.60 | Stopped |
| **Total** | **433.913** | **257.829** |

Observed decrease: **176.084 MiB (40.6%)**. Core Compose services decreased from five to four. The historical initial five-container snapshot was 410.945 MiB, a 37.3% difference relative to the 257.829 MiB post-consolidation snapshot.

### Code consolidation

Compared with the original main-branch snapshot `c4b0984`, the verified merged revision `6c70f02` has 2,002 text-line insertions and 9,333 text-line deletions, a **net reduction of 7,331 tracked text lines** across 50 changed files. This mainly reflects retirement of duplicate legacy scripts/configurations rather than a 7,331-line reduction in the running API. The comparison excludes this documentation update.

### Interpretation and limitations

These are **historical local benchmarks**, not fresh measurements of the final security-hardened or Minikube deployments. The added per-request ownership lookup may change latency, and Kubernetes system/monitoring resources are not included in the Compose memory snapshots. The latency samples are sequential, small and not independently repeated under controlled concurrency. End-to-end throughput, cold/warm latency distributions, peak memory and Docker host overhead have not been benchmarked. The demo's 98% training accuracy on randomly generated data is not out-of-sample predictive performance.

## 5. Validation and merge history

| Verification | Result |
| --- | --- |
| Initial Compose health, training, prediction, data reconciliation and feature fallback | Passed |
| LRU cache tested with unchanged prediction output; one model load observed for the tested model | Passed |
| Hardened Compose build and all four service health checks on Windows Docker Desktop | Passed |
| Local security test suite, seven tests | Passed (7/7) |
| Local integration smoke test | Passed |
| Kubernetes manifests checked against version 1.34 schemas | Passed (14/14 objects) |
| Ansible syntax and simulated fresh, existing and missing-secret deployments | Passed |
| Compact platform GitHub Actions integration check | Passed |
| Minikube GitHub Actions integration check (Terraform, Ansible, Kubernetes, platform tests and monitoring) | Passed |
| PR #3 merge commit tree compared with tested branch commit | Passed; identical tracked content |

The Minikube integration was validated in the disposable GitHub Actions environment. A separate local Minikube installation on the user's Windows/WSL machine has not been independently exercised during this refactoring. Terraform's provider process could not execute in the preliminary inspection sandbox due to its socket restriction; the subsequent real Minikube CI check passed.

| Commit | Milestone |
| --- | --- |
| [e587f5a](https://github.com/ce-r/ml_system/commit/e587f5a) | Functional compact baseline |
| [3e14f80](https://github.com/ce-r/ml_system/commit/3e14f80) | Model caching and latency measurements |
| [73ea7b5](https://github.com/ce-r/ml_system/commit/73ea7b5) | PostgreSQL consolidation |
| [7f312ef](https://github.com/ce-r/ml_system/commit/7f312ef) | Initial refactoring documentation |
| [2517ac0](https://github.com/ce-r/ml_system/commit/2517ac0) | Merge PR #2 |
| [6e1725d](https://github.com/ce-r/ml_system/commit/6e1725d) | Authentication, authorization and automated testing |
| [540b054](https://github.com/ce-r/ml_system/commit/540b054) | Integrated infrastructure-as-code deployment |
| [6c70f02](https://github.com/ce-r/ml_system/commit/6c70f02) | Merge PR #3 |

## 6. Deployment and repository navigation

| File or directory | Role |
| --- | --- |
| [README.md](README.md) | Current quickstart and operating instructions |
| [compose.yaml](compose.yaml) | Four-service local deployment |
| [infrastructure/minio/Dockerfile](infrastructure/minio/Dockerfile) | Pinned MinIO source build |
| [ml-platform-enterprise-local/services/ml-platform/](ml-platform-enterprise-local/services/ml-platform/) | Shared FastAPI application, security module, schema, Dockerfile, dependencies and tests |
| [ml-platform-enterprise-local/infrastructure/terraform/compact/](ml-platform-enterprise-local/infrastructure/terraform/compact/) | Active Terraform foundation and provider lockfile |
| [ml-platform-enterprise-local/infrastructure/ansible/](ml-platform-enterprise-local/infrastructure/ansible/) | Deployment orchestration and local image loading |
| [ml-platform-enterprise-local/infrastructure/kubernetes/](ml-platform-enterprise-local/infrastructure/kubernetes/) | Core workload/service manifests and optional monitoring |
| [.github/workflows/ci.yml](.github/workflows/ci.yml) | Compose CI |
| [.github/workflows/kubernetes-ci.yml](.github/workflows/kubernetes-ci.yml) | Minikube integration CI |
| [benchmarks/model_cache_latency.csv](benchmarks/model_cache_latency.csv) | Raw initial inference benchmark evidence |

Do not regenerate existing credentials, delete persistent volumes, apply the old Terraform state to the new module, or run old generator scripts against the hardened platform. Original versions are available through Git history. Compose data has not been transferred automatically to Minikube.

## 7. Beyond the refactoring scope

The refactoring is complete as a tested **local MLOps and infrastructure-as-code template**, not a claim of internet-facing production readiness. Future work should be independently scoped:

1. Benchmark the final secured API with repeated, randomized cold/warm and concurrent load trials; measure throughput, memory and CPU.
2. Replace synthetic training with real dataset loading, provenance, appropriate hold-outs and meaningful model evaluation.
3. Introduce background training workers, concurrency-safe initialization/cache semantics, reliable failure recovery, backup/restore drills and explicit model artifact versioning.
4. Harden for production exposure: maintained dependencies and object storage, TLS, ingress/network policy, rate limits, secret protection and account lifecycle. The current Kubernetes deployment uses one API replica and local port-forwarding; horizontal scaling and high availability are not yet validated.

**Conclusion:** The completed refactoring retains the intended enterprise tooling while consolidating the running application, preserving verified historical data, reducing initial measured inference overhead and database memory footprint, strengthening access control and establishing automated tests for both deployment workflows.
