output "app_url" {
  description = "The public HTTPS URL of the application (direct mode: the AWS-managed Web Function endpoint; cloudfront mode: the distribution)."
  value = var.deploy_workloads ? (
    var.frontend_mode == "cloudfront" ? "https://${aws_cloudfront_distribution.main[0].domain_name}" : "https://${aws_lambdaweb_function_endpoint.ssr[0].domain_name}"
  ) : "not deployed yet (deploy_workloads = false)"
}

output "alb_dns_name" {
  description = "Public ALB (used by the simulator and by the SvelteKit Lambda). Clients must trust the project CA."
  value       = aws_lb.main.dns_name
}

output "ecr_repository_urls" {
  value = { for k, r in aws_ecr_repository.repo : k => r.repository_url }
}

output "frontend_bucket" {
  value = aws_s3_bucket.frontend.id
}

output "artifact_bucket" {
  value = aws_s3_bucket.artifacts.id
}

output "rds_endpoint" {
  value = aws_db_instance.main.address
}

output "rds_master_secret_arn" {
  description = "Secrets Manager secret RDS generated for the master user (used once, by the database bootstrap step)."
  value       = aws_db_instance.main.master_user_secret[0].secret_arn
}

output "backend_ca_pem" {
  description = "Public certificate of the project CA that signs the ALB certificate (give it to the simulator / Postman)."
  value       = tls_self_signed_cert.ca.cert_pem
}

output "jwt_public_key_pem" {
  value = tls_private_key.jwt.public_key_pem
}

output "dashboard_name" {
  value = aws_cloudwatch_dashboard.main.dashboard_name
}
