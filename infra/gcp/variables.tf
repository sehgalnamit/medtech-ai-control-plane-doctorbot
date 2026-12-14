variable "project_id" {
  description = "Google Cloud project ID to deploy into."
  type        = string

  validation {
    condition     = length(var.project_id) > 0
    error_message = "project_id must not be empty."
  }
}

variable "region" {
  description = "Region for Cloud Run and Artifact Registry."
  type        = string
  default     = "us-central1"
}

variable "name_prefix" {
  description = "Short lowercase prefix for resource names."
  type        = string
  default     = "medtechcp"

  validation {
    condition     = can(regex("^[a-z][a-z0-9-]{2,19}$", var.name_prefix))
    error_message = "name_prefix must be 3-20 chars: lowercase letters, digits, hyphens, starting with a letter."
  }
}

variable "container_image" {
  description = "Container image for the control plane API. Default is a placeholder; push yours to Artifact Registry and override."
  type        = string
  default     = "us-docker.pkg.dev/cloudrun/container/hello"
}

variable "container_port" {
  description = "Port the container listens on."
  type        = number
  default     = 8000
}

variable "min_instances" {
  description = "Minimum Cloud Run instances (0 = scale to zero)."
  type        = number
  default     = 0
}

variable "max_instances" {
  description = "Maximum Cloud Run instances."
  type        = number
  default     = 3
}

variable "allow_unauthenticated" {
  description = "Grant roles/run.invoker to allUsers (public access). Keep false unless the app's own API_KEYS auth is enabled."
  type        = bool
  default     = false
}

variable "deletion_protection" {
  description = "Protect the Cloud Run service from deletion by Terraform."
  type        = bool
  default     = false
}

variable "llm_provider" {
  description = "LLM_PROVIDER value: vertex_ai (default), free_cloud, or mock."
  type        = string
  default     = "vertex_ai"
}

variable "llm_model_name" {
  description = "LLM_MODEL_NAME value."
  type        = string
  default     = "google/gemini-2.0-flash"
}

variable "data_mode" {
  description = "demo = bundled synthetic data; live = real public data ingested into SQLite under /data (ephemeral on Cloud Run: use min_instances = max_instances = 1 and re-run ingestion after restarts, or move to Cloud SQL)."
  type        = string
  default     = "demo"

  validation {
    condition     = contains(["demo", "live"], var.data_mode)
    error_message = "data_mode must be demo or live."
  }
}

variable "vertex_location" {
  description = "VERTEX_LOCATION value (Vertex AI region)."
  type        = string
  default     = "us-central1"
}

variable "free_llm_base_url" {
  description = "FREE_LLM_BASE_URL for LLM_PROVIDER=free_cloud, e.g. https://generativelanguage.googleapis.com/v1beta/openai/. Empty = not set."
  type        = string
  default     = ""
}

variable "free_llm_api_key" {
  description = "FREE_LLM_API_KEY (e.g. a Gemini API key). Empty = no secret is created."
  type        = string
  default     = ""
  sensitive   = true
}

variable "api_keys" {
  description = "API_KEYS value, in the format the app expects. Empty = no secret is created and the API runs in open demo mode."
  type        = string
  default     = ""
  sensitive   = true
}

variable "labels" {
  description = "Labels applied to supporting resources."
  type        = map(string)
  default     = { app = "medtech-ai-control-plane" }
}

# Optional next step (not required): Cloud SQL for PostgreSQL to replace ephemeral SQLite.
# variable "enable_cloud_sql" {
#   description = "Provision Cloud SQL (Postgres) for durable graph storage. Requires app support for a Postgres GRAPH_BACKEND."
#   type        = bool
#   default     = false
# }
