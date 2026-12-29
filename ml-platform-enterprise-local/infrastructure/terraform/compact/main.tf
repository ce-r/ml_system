terraform {
  required_version = ">= 1.5, < 2.0"

  required_providers {
    kubernetes = {
      source  = "hashicorp/kubernetes"
      version = "~> 2.38"
    }
  }
}

variable "kubeconfig" {
  type    = string
  default = "~/.kube/config"
}

variable "context" {
  type    = string
  default = "minikube"
}

variable "namespace" {
  type    = string
  default = "ml-system-refactor"
}

variable "storage_class" {
  type        = string
  default     = null
  description = "Use the cluster default dynamic provisioner if null."
}

variable "postgres_storage" {
  type    = string
  default = "2Gi"
}

variable "minio_storage" {
  type    = string
  default = "2Gi"
}

provider "kubernetes" {
  config_path    = pathexpand(var.kubeconfig)
  config_context = var.context
}

resource "kubernetes_namespace_v1" "platform" {
  metadata {
    name = var.namespace
    labels = {
      "app.kubernetes.io/part-of"    = "ml-system"
      "app.kubernetes.io/managed-by" = "terraform"
    }
  }

  lifecycle {
    prevent_destroy = true
  }
}

resource "kubernetes_persistent_volume_claim_v1" "platform" {
  for_each = {
    "postgres-data" = var.postgres_storage
    "minio-data"    = var.minio_storage
  }

  metadata {
    name      = each.key
    namespace = kubernetes_namespace_v1.platform.metadata[0].name
  }

  spec {
    access_modes       = ["ReadWriteOnce"]
    storage_class_name = var.storage_class

    resources {
      requests = {
        storage = each.value
      }
    }
  }

  # Some provisioners bind a claim only after a consuming pod is scheduled.
  wait_until_bound = false

  lifecycle {
    prevent_destroy = true
  }
}

output "namespace" {
  value = kubernetes_namespace_v1.platform.metadata[0].name
}

output "persistent_volume_claims" {
  value = { for key, claim in kubernetes_persistent_volume_claim_v1.platform : key => claim.metadata[0].name }
}
