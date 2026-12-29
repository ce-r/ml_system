# Terraform foundation

The active Terraform module is [compact/](compact/). It provisions the
Kubernetes namespace and the two persistent volume claims used by the
PostgreSQL and MinIO workloads. The existing Minikube cluster is the
infrastructure provider; the application manifests are applied by Ansible.

The module uses an explicit kubeconfig and context, plus a separate local
Terraform workspace for each Minikube profile/namespace pair. It deliberately
does not use the old state that may still exist in this parent directory.
Never move the old state into `compact/` or delete old volumes as part of
this deployment. Secrets are not Terraform resources and are not stored in
Terraform state.

Both namespace and claims have `prevent_destroy` guards. They do not protect
against deleting the Minikube cluster or manually deleting resources with
kubectl. Make backups before any intentional teardown.
