# Integrated infrastructure: Minikube

The compact Docker Compose and Kubernetes paths run the **same** API
Dockerfile, source code, security tests, models and database schema.

| Tool | Responsibility |
| --- | --- |
| Docker | Build API and pinned MinIO images; shared with Compose |
| Terraform | Provision namespace and PostgreSQL/MinIO persistent volume claims |
| Ansible | Verify tooling, apply Terraform, create/reuse Kubernetes credentials, build and load images, apply manifests and wait for readiness |
| Kubernetes (Minikube) | Schedule and supervise the application, internal services and persistent workloads |
| Prometheus and Grafana | Optional observability through existing API metrics |
| GitHub Actions | Execute independent Compose and Minikube integration tests |

Terraform owns the namespace and the persistent claims. Ansible applies the
workload and service manifests in `kubernetes/` after provisioning. No
workload is managed by both tools, and no secret is written to Terraform
state or committed to Git.

## Local prerequisites

Use a Linux control shell (WSL on Windows) with Docker Desktop WSL integration
enabled, Git, Minikube, kubectl, Terraform >= 1.5 and ansible-core >= 2.17.
Install tools using their official installation documentation:

- [Docker Desktop WSL](https://docs.docker.com/desktop/features/wsl/)
- [Minikube](https://minikube.sigs.k8s.io/docs/start/)
- [kubectl](https://kubernetes.io/docs/tasks/tools/)
- [Terraform](https://developer.hashicorp.com/terraform/install)
- [Ansible](https://docs.ansible.com/ansible/latest/installation_guide/intro_installation.html)

Run from the repository root in WSL. Start Minikube **only if it is not already
running**, or continue using your existing Minikube profile and its Docker
driver. A separate Kubernetes namespace is used by default to avoid the
legacy `ml-platform` namespace and the existing Compose database volumes.

```bash
minikube start --driver=docker --cpus=4 --memory=4096
```

```bash
ansible-playbook -i ml-platform-enterprise-local/infrastructure/ansible/inventory.yml ml-platform-enterprise-local/infrastructure/ansible/playbook.yml -e run_smoke_tests=true
```

The playbook defaults to the `minikube` profile and `ml-system-refactor`
namespace. For a different running profile supply
`-e minikube_profile=YOUR_PROFILE`. The Terraform workspace is scoped
to the profile and namespace. A custom kubeconfig can be supplied with
`-e kubeconfig_path=/absolute/path/to/config`.

The same playbook may be rerun to deploy new images; content-derived image
tags trigger Kubernetes rollout only when the built image changes. The
credential Secret is created only if absent; if a deployment has data claims
but its Secret is missing, the playbook stops rather than generating
replacement passwords. No existing Compose volume or historical Terraform
state is reused.

The test option creates uniquely named synthetic test records inside the
Kubernetes database. Omit it for ordinary deployment without test records.

## Access and testing

Inspect status:

```bash
kubectl --context minikube -n ml-system-refactor get pods,services,pvc
```

Open the API with a loopback-only port forward, using port 8009 to avoid the
existing Compose API on 8008:

```bash
kubectl --context minikube -n ml-system-refactor port-forward service/ml-platform-api 8009:8000
```

In a second terminal or browser use http://localhost:8009/docs or
http://localhost:8009/health. Register/login separately from Compose:
these are independent deployments and databases.

Run the same tests independently:

```bash
kubectl --context minikube -n ml-system-refactor exec deployment/ml-platform-api -- python -m unittest discover -s tests -p 'test_*.py' -v
```

```bash
kubectl --context minikube -n ml-system-refactor exec deployment/ml-platform-api -- python tests/smoke_test.py
```

## Optional observability

To also deploy Prometheus and Grafana, pass `-e enable_monitoring=true`
to the playbook. Monitoring is opt-in to keep the default workload compact.
These are local development monitoring instances with ephemeral storage.

```bash
kubectl --context minikube -n ml-system-refactor port-forward service/prometheus 9090:9090
```

```bash
kubectl --context minikube -n ml-system-refactor port-forward service/grafana 3000:3000
```

Grafana uses its generated credential, stored in the Kubernetes Secret.
Retrieve it privately only if needed:

```bash
kubectl --context minikube -n ml-system-refactor get secret ml-platform-credentials -o jsonpath='{.data.GRAFANA_ADMIN_PASSWORD}' | base64 --decode
```

Do not post the output or copy it into Git. The user is `admin`.
The Prometheus data source is provisioned automatically, and Prometheus
scrapes the API's `/metrics` endpoint over its internal service.
Setting monitoring to false on subsequent runs leaves previously deployed
monitoring intact; it does not destroy resources.

## Safety and limitations

- The original Docker Compose deployment remains unchanged and validated.
  Kubernetes uses a separate database, object store and credentials.
  Copying datasets, metadata or model artifacts between deployments requires
  a separate, explicit migration.
- The old Terraform state in the parent directory is not used. Do not run
  `terraform destroy`, delete the namespace or delete the Minikube profile
  if it contains data you want to retain. Terraform's prevent-destroy guards
  protect its namespace and claims, not against manual cluster deletion.
- Database, Redis, MinIO and monitoring Services are ClusterIP only. The
  default access path is local port-forwarding; public ingress, TLS,
  secrets encryption at rest, actual HA/scaling and production backups are
  not implemented or claimed.
- The API uses one replica and a Recreate strategy to avoid overlapping
  startup initialization of tables and buckets. Redis is a single-instance
  bounded, disposable cache. PostgreSQL and MinIO use persistent claims.
  Multi-replica training and cache behavior require separate tests.
- The old monolithic installer/generator scripts and contradictory MongoDB
  deployments remain recoverable in the initial merged commit
  `2517ac0`. They would regenerate old application code and should not
  be executed against this branch. Their useful Terraform, Kubernetes,
  Ansible and monitoring responsibilities are implemented in this
  integrated workflow instead.
- Provisioning does not publish container images to a registry, install
  packages system-wide, or alter the Compose deployment. Kubernetes API
  credentials and Minikube must point to the chosen local profile.
