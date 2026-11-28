# Terraform (validated offline; never planned or applied)

Source for the AWS architecture described in [docs/AWS_DEPLOYMENT.md](../../docs/AWS_DEPLOYMENT.md): VPC with public, private application and private data subnets, a public ALB, Fargate services with autoscaling, private ECR, RDS PostgreSQL, DynamoDB, EventBridge, SQS, Lambda, S3 and CloudFront, Secrets Manager, least-privilege IAM, security groups, network ACLs, TLS and CloudWatch.

* **Validation status:** `terraform fmt -check` and `terraform validate` pass (Terraform 1.17.2, AWS provider 6.74, run offline without credentials). `plan` and `apply` have never run. `tests/test_terraform_static.py` adds text-level consistency and safety checks. Use a project-scoped Terraform with `TF_DATA_DIR` outside the repository.
* **Account guard:** `allowed_account_ids` has no default; supply it from an untracked tfvars file. Copy `terraform.tfvars.example` outside the repository.
* **State:** local on purpose and outside the repository (it contains generated keys). Never commit state or real tfvars (both are git-ignored).
* **Nothing here may be applied** without the gates and approvals in the runbook.

| File | Contents |
|---|---|
| `versions.tf`, `main.tf`, `variables.tf` | providers, the service table, inputs |
| `network.tf`, `security_groups.tf` | VPC, subnets, routing, NAT or endpoints, network ACLs, security groups |
| `data.tf` | ECR, RDS (IAM auth, TLS only), DynamoDB |
| `messaging.tf` | EventBridge, SQS, partner-event Lambda |
| `ecs.tf`, `alb.tf` | cluster, task definitions, services, autoscaling, ALB and routing |
| `secrets.tf`, `tls.tf`, `iam.tf` | generated keys and secrets, project CA and ALB certificate, roles |
| `frontend.tf` | S3, CloudFront with origin access control, SvelteKit on a Lambda Web Function |
| `build.tf`, `dbinit.tf` | in-account image builds (CodeBuild), one-shot database bootstrap and migrations |
| `observability.tf`, `outputs.tf` | alarms, dashboard, SNS, outputs |
