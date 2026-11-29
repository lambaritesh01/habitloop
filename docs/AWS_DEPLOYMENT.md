# AWS deployment: status, design decisions and runbook

**Status: DEPLOYED (temporary, direct mode).** The stack was created from `infra/terraform` on 2026-11-28 in a personal AWS account (us-east-1, Free plan) and validated over HTTPS at the API and form-POST level (39 cloud checks plus a recommendation run). It is torn down after the review period (seven-day lifetime). Account identifiers, the live URL and billing figures are deliberately kept out of this repository.

**CloudFront is NOT part of the deployed system.** AWS refuses to create CloudFront distributions in this account until it is verified through an AWS Support case (`Your account must be verified before you can add new CloudFront resources`). The deployed system therefore uses `frontend_mode = "direct"`: the AWS-managed regional HTTPS endpoint of a Lambda Web Function. **This is not a CDN** (no edge caching, no WAF, no global distribution). The CloudFront design below is kept in Terraform as `frontend_mode = "cloudfront"` and is restored by changing that variable once the account is verified.

The network diagram of what is actually deployed is in [AWS_DEPLOYED_ARCHITECTURE.md](AWS_DEPLOYED_ARCHITECTURE.md). The diagram in section 1 is the **proposed CloudFront variant**, not the deployed one.

## 1. Proposed CloudFront variant (not deployed)

```mermaid
flowchart TB
  BR[Browser] -->|HTTPS, default CloudFront certificate| CF[CloudFront]
  CF -->|/_app/immutable/*  OAC sigv4| S3[(S3 static assets, private)]
  CF -->|dynamic + form POST, OAC always-amz-auth| WF[Lambda Web Function endpoint IamAuth<br/>SvelteKit server]
  WF -->|HTTPS, trusts only the project CA| ALB[Public ALB 443]
  ALB --> SVC[Fargate services in private subnets]
  SVC --> RDS[(RDS, private data subnets)]
```

## 2. Deployed design (direct mode), in brief

| Layer | What exists |
|---|---|
| Entry | Lambda Web Function endpoint (`ApplicationManaged` auth, rate ceiling 100 rps, at most 4 environments); SvelteKit enforces sessions, CSRF origin checks and authorization |
| Edge to backend | HTTPS to the public ALB; the ALB certificate is signed by a project CA that the Node server trusts exclusively (host-name verification on) |
| Compute | 12 Fargate services (6 APIs, 6 loops), private subnets, per-workload IAM roles, CPU target-tracking autoscaling; one Lambda (Python 3.14) for partner events |
| Data | RDS PostgreSQL 17 (private, encrypted, IAM authentication, no passwords for application roles), DynamoDB analytics projection |
| Messaging | EventBridge bus and rule, SQS analytics queue, two DLQs |
| Network | VPC 10.30.0.0/16, two AZs, public / application / data subnets, three network ACLs, five security groups, one NAT gateway, S3 and DynamoDB gateway endpoints |
| Images | seven private ECR repositories; built by a temporary EC2 instance because CodeBuild has a zero-concurrency quota on a new account |
| Operations | CloudWatch log groups per service, dashboard `habitloop`, alarms; Secrets Manager for the JWT key, the partner master key and the RDS-managed master secret |

Gate decisions (G0) and what the real deployment proved: Fargate, NAT, RDS IAM authentication, the project-CA pinned call from Node 24, the EventBridge to Lambda path and Lambda Web Functions all work on the Free plan. CodeBuild does not (quota 0). Retry layers are configured as documented (EventBridge target 1 h / 3 attempts with DLQ, Lambda two async retries with on-failure DLQ, SQS `maxReceiveCount` 5 with DLQ); failure injection was not exercised.

## 3. Deploy and teardown

Prerequisites: Terraform 1.17+, an AWS profile for a personal account, `scripts/deploy/build_packages.py` for the Lambda zips. Deployment is staged: `deploy_workloads = false` creates network, data, ALB, messaging and ECR; push the images; run the `habitloop-db-init` task; then `deploy_workloads = true`. Set `frontend_mode` to `direct` (default) or `cloudfront`. State and variable files are kept outside the repository. Teardown is `terraform destroy` with the same variable file; buckets use `force_destroy`, ECR `force_delete`, RDS has no final snapshot. Afterwards verify (read-only) that no ALB, NAT gateway, Elastic IP, RDS instance or snapshot, ECS cluster, Lambda function, ECR repository, S3 bucket, secret, log group or IAM role named `habitloop-*` remains. Billing alerts are notifications, not caps: teardown is the only stop.

Validate a deployment with `scripts/deploy/cloud_validate.py` (environment variables `HL_APP_URL`, `HL_ALB_URL`, `HL_ALB_CA`; add `--recommendation` after the one-shot `habitloop-seed` task has loaded history).

## 4. Evidence and recording

Console screenshots and the screen recording are produced manually by the deployment owner; see the checklist and recording script in the local submission checklist. No screenshot in this repository is AWS evidence.
