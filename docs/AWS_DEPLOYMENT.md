# AWS deployment preparation (nothing is deployed)

**Status:** the Terraform configuration passes `terraform fmt` and `terraform validate` (Terraform 1.17.2, AWS provider 6.74, offline: no
credentials, no plan, no apply), the Lambda packages build locally and the packaged frontend answers requests from its zip. **No AWS call was
made and no resource exists.** Behaviour on the AWS Free plan, the real form-POST round trip, TLS pinning from Lambda to the ALB, IAM-token database
logins and pricing remain unverified until the smoke tests in section 4. Screenshots, recordings and resource identifiers from a deployment do not exist
and must not be fabricated. Account, credit and billing details are kept out of this repository.

## 1. Proposed architecture and request flow

```mermaid
flowchart TB
  BR[Browser] -->|HTTPS, default CloudFront certificate| CF[CloudFront]
  SIM[Simulator / Postman] -->|HTTPS, pinned project CA| ALB
  CF -->|/_app/immutable/*  OAC sigv4| S3[(S3 static assets, private)]
  CF -->|dynamic + form POST, OAC always-amz-auth, unsigned payload| WF[Lambda Web Function endpoint IamAuth\nSvelteKit server nodejs24.x arm64]
  WF -->|HTTPS, trusts only the project CA| ALB
  subgraph VPC["VPC 10.30.0.0/16 (two AZs)"]
    subgraph PUB["Public subnets"]
      ALB[Public ALB 443, 80 redirects]
      NAT[NAT gateway AZ a, or endpoints]
    end
    subgraph APP["Private application subnets"]
      SVC["Fargate: user, activity, challenge,\nintegration, analytics, recommendation"]
      LOOPS["Fargate loops: relay, integration-relay, worker,\nchallenge-relay, analytics-consumer, scheduler"]
      LMB[Lambda: partner-event processor]
      INIT["One-shot task: db-init\n(bootstrap, migrations)"]
    end
    subgraph DATA["Private data subnets (no route off the VPC)"]
      RDS[(RDS PostgreSQL, TLS only, IAM auth)]
    end
    GW{{Gateway endpoints S3, DynamoDB}}
  end
  ALB -->|HTTP 8001-8006, security group only| SVC
  SVC -->|5432 TLS, IAM token| RDS
  LOOPS -->|5432| RDS
  LMB -->|5432| RDS
  INIT -->|5432| RDS
  LOOPS -->|PutEvents| EB[EventBridge bus]
  EB -->|partner.event.received, retry + DLQ| LMB
  LMB -.->|async retries, on-failure| DLQ1[SQS processor DLQ]
  EB -->|activity and challenge events| SQS[SQS analytics queue]
  SQS -.->|5 receives| DLQ2[SQS analytics DLQ]
  SQS --> LOOPS
  SVC -.-> GW --> DDB[(DynamoDB analytics projection)]
  APP --> NAT
  CB[CodeBuild in the account] -->|docker build + push| ECR[(private ECR)]
  ECR -->|image pull| SVC
```

Trust boundaries: internet to CloudFront and the ALB; CloudFront/ALB to the application subnets; application to the data subnets. Only the ALB security
group is open to the internet (443 and 80). Network ACLs are stateless and list the ephemeral return ports. The data subnets have no route off the VPC.

## 2. Gate G0 decisions (documentation and provider checks done; account checks pending)

| # | Question | Decision | Evidence and what is still unproven |
|---|---|---|---|
| G0-1 | Fargate on the Free plan | Keep Fargate; fall back to ECS on EC2 (same task definitions) if refused | AWS's Free-plan page lists eligible services only by reference; Fargate and NAT are not named. **Unverified**: needs the account (smoke test S2) |
| G0-2 | Private subnet connectivity and NAT vs endpoints | Variable `egress_mode`. Recommended for the demo: one NAT gateway | NAT about USD 1.15/day (hour + 1-2 GB); six interface endpoints in one AZ about USD 1.44/day plus data; both keep the free S3 and DynamoDB gateway endpoints. A NAT instance is cheaper but self-managed; public-subnet tasks would violate "private ECS services" |
| G0-3 | RDS IAM authentication and bootstrap | Opt-in `HL_DB_IAM_AUTH=1` hook (unit-tested); `scripts/deploy/rds_bootstrap.py` turns `bootstrap.sql` into a password-less `GRANT rds_iam` variant and runs it with the RDS-managed master secret; the same one-shot task then runs the five migrations as `migrator` with a token | Transformation unit-tested (3 tests); execution against RDS **unverified** (smoke test S3) |
| G0-4 | Image publication | CodeBuild in the account builds from a `git archive` zip in S3 and pushes to ECR (`build.tf`, `infra/deploy/buildspec.yml`); no credential leaves AWS | Alternatives: a manually dispatched workflow with GitHub OIDC (needs a new CI authorisation); local Docker (not installed). CodeBuild Free-plan eligibility **unverified** |
| G0-5 | CloudFront origin authentication and SvelteKit form POSTs | **Revised.** Lambda Web Function endpoint with `IamAuth` plus CloudFront OAC with signing behaviour `always-amz-auth` | AWS documentation: for Web Function origins "CloudFront signs the origin request with an unsigned payload (`UNSIGNED-PAYLOAD`)", the client needs no body hash and only the distribution may invoke the endpoint. The Function URL design still requires the client to send `x-amz-content-sha256` ("Lambda doesn't support unsigned payloads"). The old design (public Function URL plus a secret header, commit a264957) is the fallback. Terraform provider resources `aws_lambdaweb_*` exist (checked in the provider schema). Free-plan eligibility, per-unit pricing and a real POST round trip **unverified** (smoke test S1) |
| G0-6 | Trusted TLS without a domain | Browser to CloudFront: default CloudFront certificate. Lambda to ALB: a project CA signs the ALB certificate (wildcard SAN for the regional ELB suffix, imported into ACM) and the server trusts **only** that CA via `tls.setDefaultCACertificates`; certificate and host-name verification stay on | Whether `fetch` honours that call on Node 24 is **unverified** (smoke test S1); the CA key lives in the local Terraform state |
| G0-7 | Retry layers (current AWS documentation) | Producer: `PutEvents` can return HTTP 200 with failed entries, so the relay treats any failed entry as a delivery failure and keeps the outbox row (already implemented and tested). Rule target: default retry 24 h / 185 attempts, configured to 1 h / 3 attempts with a target DLQ. Lambda: two asynchronous retries, event age 1 h, on-failure destination = processor DLQ. SQS: `maxReceiveCount` 5 to a DLQ with 14-day retention | Documented; behaviour in the real account unverified |

A deployment blocker was found and fixed locally: the startup guard rejected `HL_ENV=aws` unconditionally. Cloud mode is now an explicit opt-in
(`HL_ALLOW_AWS_RUNTIME=1`, set only in the deployed task definitions) and refuses local dummy credentials and emulator endpoints (6 tests).

### Smoke test S1 result (run against the real account, then destroyed)

Lambda Web Function eligibility on the Free plan in us-east-1: **confirmed** (revision and IamAuth endpoint were created). Three configuration requirements were discovered and are now in Terraform: the code bucket needs S3 versioning; its policy must allow `lambda.amazonaws.com` to read the object; CloudFront does not accept `x-forwarded-proto` in an origin request policy (use `CloudFront-Forwarded-Proto`). **CloudFront distribution creation was refused** ("Your account must be verified before you can add new CloudFront resources"): an AWS Support account-verification case is required before the application can be deployed. The OAC form-POST round trip is therefore still untested. Terraform plan: 261 resources to create, 0 to change or destroy.

## 3. Deployment packages (built locally, nothing uploaded)

| Asset | How | Result |
|---|---|---|
| Six service images, pipeline image | CodeBuild from `infra/deploy/buildspec.yml` (the pipeline image now also carries `scripts/deploy` and `infra/db`) | Compose already built these images on a hosted runner; the CodeBuild path is unbuilt |
| Scheduler, relay, worker, consumer | Pipeline image, one Fargate service each (`ecs.tf`) | Same modules as locally |
| SvelteKit server | `python scripts/deploy/build_packages.py frontend` then S3 | 2.2 MB zip (5.8 MB unzipped), entry file binds `AWS_LAMBDA_HTTP_ENDPOINT`; verified locally: GET `/` and `/login` return 200 from the unzipped package |
| Static assets | `build/client` to the frontend bucket | Not uploaded |
| Partner-event Lambda | `python scripts/deploy/build_packages.py events` | 35.8 MB zip (83.6 MB unzipped), Linux x86_64 wheels, Python 3.14 |
| RDS roles and migrations | `scripts/deploy/rds_bootstrap.py` and Alembic in the `db-init` task | Unit-tested transformation only |
| DynamoDB, EventBridge, SQS, IAM, security groups, NACLs, CloudWatch | `infra/terraform` (about 150 resource instances) | `terraform validate` passes; no plan has run |

## 4. Smoke tests that settle the unproven points (each needs approval; estimated cost USD 0.5-1 in total)

* **S0 (free):** identity, plan, credit balance, existing resources, quotas (read-only).
* **S1 (about USD 0.05, 30 min):** apply only the S3 bucket, the Web Function, its endpoint, the OAC, the distribution and the CloudFront Function; POST a form through CloudFront, check the Host header handling and the pinned-CA call (against a throw-away ALB in S2).
* **S2 (about USD 0.2, 1.5 h):** VPC, one NAT, an ALB with the imported certificate and one Fargate task; proves Fargate and NAT eligibility and private connectivity.
* **S3 (about USD 0.05, 1 h):** RDS `db.t4g.micro` plus the `db-init` task; proves eligibility, IAM-token login and the bootstrap.
* **S4 (about USD 0.03):** one CodeBuild image build.
After each smoke test, `terraform destroy` the subset and verify nothing remains.

## 5. Estimated consumption (list prices, not measured; Terraform quantities)

| Item | Quantity | USD per day |
|---|---|---|
| Fargate | 12 tasks x 0.25 vCPU / 0.5 GB x 24 h (USD 0.04048 per vCPU-h, 0.004445 per GB-h) | 3.56 |
| ALB | 1 x USD 0.0225 per hour + about 1 LCU | 0.73 |
| NAT gateway (or endpoints) | 1 x USD 0.045 per hour + 1-2 GB (endpoints 1.44) | 1.15 |
| Public IPv4 | 3 x USD 0.005 per hour | 0.36 |
| RDS | db.t4g.micro USD 0.016 per hour + 20 GB gp3 | 0.46 |
| Lambda Web Function | scale-to-zero; if unverified rates apply, a warm 2 GB environment costs about 0.63 per 24 h; assume 4 h active | 0.30 |
| CloudWatch | about 0.3 GB logs, 11 alarms, 1 dashboard | 0.30 |
| Secrets Manager | 3 secrets x USD 0.40 per month | 0.04 |
| ECR, S3, CloudFront, DynamoDB on-demand, EventBridge, SQS, Lambda events | small volumes | 0.15 |
| **Total** | | **about 7.1** |

One-off: CodeBuild images about USD 0.2-0.4, smoke tests USD 0.5-1, teardown about USD 0.2. Scenarios: 5 days about USD 37 (46 with 25 % contingency); 7 days about
USD 51 (64); 8 days about USD 58 (72). The proposed project cap of USD 75 is therefore tight for 8 days; 7 days is the recommended default. Billing alerts are
notifications, not hard caps; teardown is the only real stop.

## 6. Deployment and teardown runbook (each step needs the approval checkpoint; none has run)

0. **Checkpoint:** user approval of the cap, lifetime, region and the list of resources; authenticated personal profile and a fresh S0.
1. Resource ownership: every resource carries `Project=habitloop`, `ManagedBy=terraform`, `Purpose=nagp-case-study` (provider default tags) plus a `DeployedAt` tag added at apply time.
2. Smoke tests S1-S4, each followed by destroy.
3. Upload the source zip and the two Lambda packages to the artifact bucket; run the CodeBuild project; confirm seven images in ECR.
4. `terraform plan` (reviewed line by line) and a staged `apply`: network and security groups, ECR and secrets/TLS, RDS, `db-init` run (`aws ecs run-task`), messaging, ECS and ALB, frontend, observability.
5. Health: ALB target health for six services, `/api/<service>/health/ready` through the ALB (pinned CA), migrations at head, DynamoDB table present, queues present.
6. Live validation: register and log in through CloudFront, create an activity (form POST), join a challenge, send a signed simulator event to the ALB, watch the dashboard update, generate and accept a recommendation; run the autoscaling demonstration.
7. Cost monitoring: Billing console daily; alarms; compare with section 5 after 24 h and stop on a 30 % overrun.
8. Failure recovery: `terraform apply` is idempotent; a stuck service is replaced by `aws ecs update-service --force-new-deployment`; a failed `db-init` is re-run; DLQs are inspected, never ignored.
9. Evidence capture: see the console checklist below.
10. **Teardown:** `terraform destroy`; empty S3 buckets (`force_destroy` is set); then a read-only check that no ALB, NAT gateway, elastic IP, RDS instance or snapshot, ECS cluster, Lambda function, CloudFront distribution, CodeBuild project, ECR repository, log group, secret or KMS key remains.

**AWS console evidence checklist (only after a real deployment):** VPC resource map and subnets; route tables and NACLs; security groups; ALB listeners, rules and target health; ECS services and autoscaling activity; ECR repositories; RDS instance (private, IAM auth enabled); DynamoDB table; EventBridge bus, rules and DLQ; SQS queues and DLQs; Lambda functions; CloudFront distribution; S3 bucket; Secrets Manager entries (names only); CloudWatch dashboard, logs and alarms; Billing page after the run.

## 7. Recording script (5-10 minutes)

1. (30 s) Architecture and network diagram, stating clearly what is local and what is deployed. 2. (60 s) Compose or CloudFront URL: register, log in. 3. (90 s) Create an activity (form POST), join a challenge, log, mark missed. 4. (90 s) Connect the partner, send the signed event with the simulator, watch the open dashboard update. 5. (60 s) Analytics. 6. (90 s) Recommendation: generate and accept; schedule version 2 with the next-midnight date. 7. (60 s) Autoscaling demonstration and the CloudWatch dashboard (deployed run only). 8. (30 s) Teardown and cost summary. Local-Compose recordings and AWS recordings are separate files.

## 8. Unresolved dependencies

Free-plan eligibility of Fargate, NAT, CodeBuild and Lambda Web Functions; the Web Function pricing rates; the form-POST round trip; the pinned-CA call on Node 24; IAM-token database logins and the RDS bootstrap; the relay's EventBridge transport; the first CodeBuild build; credit balance and expiry; the final cap and lifetime approval.
