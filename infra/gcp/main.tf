# Reference deployment: Cloud Run + Artifact Registry + Secret Manager + Vertex AI, least-privilege runtime identity.
# NOT applied or validated against a real GCP project - review APIs, roles, org policies and quotas before use.
terraform {
  required_version = ">= 1.6"

  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
    random = {
      source  = "hashicorp/random"
      version = "~> 3.6"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

locals {
  services = [
    "run.googleapis.com",
    "artifactregistry.googleapis.com",
    "secretmanager.googleapis.com",
    "aiplatform.googleapis.com",
    "cloudbuild.googleapis.com",
    "logging.googleapis.com",
    "monitoring.googleapis.com",
    "iam.googleapis.com",
  ]

  runtime_roles = [
    "roles/aiplatform.user",
    "roles/logging.logWriter",
    "roles/monitoring.metricWriter",
  ]

  # Sensitive inputs only decide whether the optional secrets exist, so unwrap the boolean.
  create_api_keys_secret = nonsensitive(var.api_keys != "")
  create_free_llm_secret = nonsensitive(var.free_llm_api_key != "")
}

resource "google_project_service" "apis" {
  for_each           = toset(local.services)
  project            = var.project_id
  service            = each.value
  disable_on_destroy = false
}

resource "google_artifact_registry_repository" "images" {
  project       = var.project_id
  location      = var.region
  repository_id = "${var.name_prefix}-images"
  description   = "Container images for the MedTech AI control plane"
  format        = "DOCKER"
  labels        = var.labels

  depends_on = [google_project_service.apis]
}

resource "google_service_account" "runtime" {
  project      = var.project_id
  account_id   = "${var.name_prefix}-run"
  display_name = "MedTech control plane Cloud Run runtime"

  depends_on = [google_project_service.apis]
}

resource "google_project_iam_member" "runtime" {
  for_each = toset(local.runtime_roles)
  project  = var.project_id
  role     = each.value
  member   = "serviceAccount:${google_service_account.runtime.email}"
}

# ---------------------------------------------------------------- secrets
resource "random_password" "binding_secret" {
  length  = 48
  special = false
}

resource "google_secret_manager_secret" "binding_secret" {
  project   = var.project_id
  secret_id = "binding-secret"
  labels    = var.labels

  replication {
    auto {}
  }

  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_version" "binding_secret" {
  secret      = google_secret_manager_secret.binding_secret.id
  secret_data = random_password.binding_secret.result
}

resource "google_secret_manager_secret_iam_member" "binding_secret" {
  project   = var.project_id
  secret_id = google_secret_manager_secret.binding_secret.secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.runtime.email}"
}

resource "google_secret_manager_secret" "api_keys" {
  count     = local.create_api_keys_secret ? 1 : 0
  project   = var.project_id
  secret_id = "api-keys"
  labels    = var.labels

  replication {
    auto {}
  }

  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_version" "api_keys" {
  count       = local.create_api_keys_secret ? 1 : 0
  secret      = google_secret_manager_secret.api_keys[0].id
  secret_data = var.api_keys
}

resource "google_secret_manager_secret_iam_member" "api_keys" {
  count     = local.create_api_keys_secret ? 1 : 0
  project   = var.project_id
  secret_id = google_secret_manager_secret.api_keys[0].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.runtime.email}"
}

resource "google_secret_manager_secret" "free_llm_api_key" {
  count     = local.create_free_llm_secret ? 1 : 0
  project   = var.project_id
  secret_id = "free-llm-api-key"
  labels    = var.labels

  replication {
    auto {}
  }

  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_version" "free_llm_api_key" {
  count       = local.create_free_llm_secret ? 1 : 0
  secret      = google_secret_manager_secret.free_llm_api_key[0].id
  secret_data = var.free_llm_api_key
}

resource "google_secret_manager_secret_iam_member" "free_llm_api_key" {
  count     = local.create_free_llm_secret ? 1 : 0
  project   = var.project_id
  secret_id = google_secret_manager_secret.free_llm_api_key[0].secret_id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.runtime.email}"
}

# ---------------------------------------------------------------- Cloud Run
# WARNING: GRAPH_BACKEND=sqlite on /data (emptyDir) is EPHEMERAL. Data is lost on every instance restart,
# scale-to-zero and redeploy, and is NOT shared between instances. Use for demos only.
# Recommended next step for durable state: Cloud SQL (PostgreSQL) - see the commented block at the end of this file.
resource "google_cloud_run_v2_service" "api" {
  project             = var.project_id
  name                = "${var.name_prefix}-api"
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_ALL"
  deletion_protection = var.deletion_protection
  labels              = var.labels

  template {
    service_account       = google_service_account.runtime.email
    execution_environment = "EXECUTION_ENVIRONMENT_GEN2"

    scaling {
      min_instance_count = var.min_instances
      max_instance_count = var.max_instances
    }

    volumes {
      name = "data"
      empty_dir {
        medium     = "MEMORY"
        size_limit = "256Mi"
      }
    }

    containers {
      image = var.container_image

      ports {
        container_port = var.container_port
      }

      resources {
        limits = {
          cpu    = "1"
          memory = "1Gi"
        }
      }

      volume_mounts {
        name       = "data"
        mount_path = "/data"
      }

      env {
        name  = "LLM_PROVIDER"
        value = var.llm_provider
      }
      env {
        name  = "VERTEX_PROJECT"
        value = var.project_id
      }
      env {
        name  = "VERTEX_LOCATION"
        value = var.vertex_location
      }
      env {
        name  = "LLM_MODEL_NAME"
        value = var.llm_model_name
      }
      env {
        name  = "GRAPH_BACKEND"
        value = "sqlite"
      }
      env {
        name  = "GRAPH_DB_PATH"
        value = "/data/graph.sqlite"
      }
      env {
        name  = "DATA_DIR"
        value = "/data"
      }
      env {
        name  = "DATA_MODE"
        value = var.data_mode
      }

      dynamic "env" {
        for_each = var.free_llm_base_url != "" ? [var.free_llm_base_url] : []
        content {
          name  = "FREE_LLM_BASE_URL"
          value = env.value
        }
      }

      env {
        name = "BINDING_SECRET"
        value_source {
          secret_key_ref {
            secret  = google_secret_manager_secret.binding_secret.secret_id
            version = "latest"
          }
        }
      }

      dynamic "env" {
        for_each = local.create_api_keys_secret ? [1] : []
        content {
          name = "API_KEYS"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.api_keys[0].secret_id
              version = "latest"
            }
          }
        }
      }

      dynamic "env" {
        for_each = local.create_free_llm_secret ? [1] : []
        content {
          name = "FREE_LLM_API_KEY"
          value_source {
            secret_key_ref {
              secret  = google_secret_manager_secret.free_llm_api_key[0].secret_id
              version = "latest"
            }
          }
        }
      }

      startup_probe {
        initial_delay_seconds = 0
        period_seconds        = 5
        timeout_seconds       = 3
        failure_threshold     = 12
        http_get {
          path = "/health"
          port = var.container_port
        }
      }

      liveness_probe {
        period_seconds    = 30
        timeout_seconds   = 5
        failure_threshold = 3
        http_get {
          path = "/health"
          port = var.container_port
        }
      }
    }
  }

  depends_on = [
    google_project_service.apis,
    google_project_iam_member.runtime,
    google_secret_manager_secret_version.binding_secret,
    google_secret_manager_secret_version.api_keys,
    google_secret_manager_secret_version.free_llm_api_key,
    google_secret_manager_secret_iam_member.binding_secret,
    google_secret_manager_secret_iam_member.api_keys,
    google_secret_manager_secret_iam_member.free_llm_api_key,
  ]
}

resource "google_cloud_run_v2_service_iam_member" "public_invoker" {
  count    = var.allow_unauthenticated ? 1 : 0
  project  = var.project_id
  location = google_cloud_run_v2_service.api.location
  name     = google_cloud_run_v2_service.api.name
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# ---------------------------------------------------------------- optional: Cloud SQL (PostgreSQL) - NOT required, disabled
# Needs a Postgres-capable GRAPH_BACKEND in the app, sqladmin.googleapis.com, roles/cloudsql.client on the runtime
# service account, and a Cloud SQL connection (volumes { cloud_sql_instance { ... } }) on the Cloud Run template.
#
# resource "google_sql_database_instance" "graph" {
#   count               = var.enable_cloud_sql ? 1 : 0
#   name                = "${var.name_prefix}-pg"
#   database_version    = "POSTGRES_16"
#   region              = var.region
#   deletion_protection = true
#
#   settings {
#     tier              = "db-custom-1-3840"
#     availability_type = "REGIONAL"
#
#     backup_configuration {
#       enabled                        = true
#       point_in_time_recovery_enabled = true
#     }
#   }
# }
