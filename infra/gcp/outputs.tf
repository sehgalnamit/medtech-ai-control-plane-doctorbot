output "service_url" {
  description = "HTTPS URL of the Cloud Run service."
  value       = google_cloud_run_v2_service.api.uri
}

output "artifact_registry_path" {
  description = "Docker repository path; push images as <path>/<image>:<tag>."
  value       = "${var.region}-docker.pkg.dev/${var.project_id}/${google_artifact_registry_repository.images.repository_id}"
}

output "service_account_email" {
  description = "Runtime service account used by Cloud Run."
  value       = google_service_account.runtime.email
}
