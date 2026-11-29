# Deployed AWS architecture (direct mode) and what is still outstanding

**Status:** HabitLoop was deployed to a personal AWS account (us-east-1) with Terraform and validated over real HTTPS, API and form POSTs. The deployed environment is temporary (seven-day lifetime) and is torn down afterwards; account identifiers, the application URL and billing details are kept out of this repository.

## CloudFront is NOT part of this deployment (disclosure)

CloudFront distribution creation is refused by AWS on the personal account until the account is verified through an AWS Support case (error `Your account must be verified before you can add new CloudFront resources`). The mandatory CloudFront requirement is therefore **outstanding**. To keep the submission moving, the frontend runs in `frontend_mode = "direct"`: the AWS-managed regional HTTPS endpoint of a Lambda Web Function (TLS terminated by AWS, certificate publicly trusted) with `ApplicationManaged` authentication, i.e. Lambda does not authenticate requests and the SvelteKit application does. **A regional endpoint is not equivalent to a CDN**: there is no edge caching, no global distribution, no WAF association (the endpoint does not support it) and no origin shielding. Protection is the application (HttpOnly Secure session cookie, CSRF origin check, hook-enforced authorization), an endpoint rate ceiling of 100 requests per second, and a cap of 4 execution environments. The original CloudFront architecture stays in Terraform as `frontend_mode = "cloudfront"`; switching back needs only that variable (plus verification of the account) and re-applying.

## Deployed architecture

![Deployed AWS network architecture](diagrams/habitloop-aws-network.png)

The rendered image above (editable source: [diagrams/make_network_diagram.py](diagrams/make_network_diagram.py), SVG: [diagrams/habitloop-aws-network.svg](diagrams/habitloop-aws-network.svg)) shows the region, VPC, two Availability Zones, the three subnet tiers, the actual frontend (Lambda Web Function) and, dashed, the intended but undeployed CloudFront and S3 hosting path. The Mermaid flow below is an equivalent request-flow view.

```mermaid
flowchart TB
  BR[Browser] -->|HTTPS, AWS-managed certificate| WF[Lambda Web Function endpoint<br/>SvelteKit server, nodejs24.x arm64<br/>ApplicationManaged, rate ceiling 100 rps]
  SIM[Simulator] -->|HTTPS, project CA pinned| ALB
  WF -->|HTTPS, project CA pinned, host verified| ALB[Public ALB 443<br/>project-CA certificate in ACM]
  subgraph VPC["VPC 10.30.0.0/16, two AZs"]
    subgraph PUB["Public subnets (ALB, NAT gateway)"]
      ALB
      NAT[NAT gateway]
    end
    subgraph APP["Private application subnets"]
      SVC["Fargate API services x6<br/>user activity challenge integration analytics recommendation"]
      LOOPS["Fargate loops x6<br/>relay, integration-relay, worker,<br/>challenge-relay, analytics-consumer, scheduler"]
      LMB[Lambda event processor python3.14]
    end
    subgraph DATA["Private data subnets"]
      RDS[(RDS PostgreSQL 17<br/>private, encrypted, IAM auth)]
    end
  end
  ALB -->|HTTP 8001-8006, security group| SVC
  SVC -->|TLS, IAM token| RDS
  LOOPS --> RDS
  LMB --> RDS
  LOOPS -->|PutEvents| EB[EventBridge bus]
  EB -->|integration.event.received| LMB
  LOOPS -->|SendMessage| SQS[SQS analytics queue + DLQ]
  SQS --> LOOPS
  SVC --> DDB[(DynamoDB analytics projection)]
  LOOPS --> DDB
  ECR[(private ECR)] --> SVC
  S3F[(S3 frontend bucket: provisioned, EMPTY, not in the request path)] -.-x WF
  CF[CloudFront: NOT DEPLOYED, blocked by account verification] -.-x S3F
  EB -.-> DLQ[Processor DLQ]
  CW[CloudWatch logs, alarms, dashboard] -.-> SVC
```

Images are built by a temporary Free-plan-eligible EC2 instance from a source zip in S3 (CodeBuild is unavailable on a new account: zero concurrent builds) and pushed to private ECR; the builder terminates itself and is destroyed.

## What was validated on the deployed system (HTTP/API level, not a browser)

`scripts/deploy/cloud_validate.py` runs 39 checks (and 7 more for the recommendation) over real HTTPS: AWS-managed TLS, pinned-CA TLS to the ALB with host-name verification (and refusal without the CA), health of all six services, registration, login and logout, secure and HttpOnly session cookie, CSRF refusal, protected-route redirect, native form POSTs (activity creation, challenge, join, log, missed, partner connect and link), duplicate protection, challenge COMPLETED through the outbox, EventBridge, Lambda and workers, an authenticated signed wearable event (wrong signature rejected, duplicate recognised, MISSED corrected to DONE), raw event persistence in RDS, DynamoDB projection through SQS, and tenant isolation. With history seeded by a one-shot cloud task (public Activity API with an injected clock, no fabricated recommendation): a genuine R1 timing recommendation, its acceptance, an idempotent second acceptance, a new schedule version 2 created from a suggestion, effective at the next local midnight. A real browser (live dashboard refresh, visual layout, accessibility) was validated earlier on a hosted runner against Docker Compose, not against this deployment.

## Defects found only by the real cloud, and fixed

The startup guard refused `HL_ENV=aws`; the User service database had no IAM-token support; the analytics service, consumer, SQS client and readiness probe were hard-wired to the local emulator; the relays used local transports (the integration relay now publishes to EventBridge); the EventBridge rule pattern did not match the event type; Lambda Web Functions need a versioned code bucket and a Lambda read policy; CloudFront rejects `x-forwarded-proto` in an origin request policy; endpoint rate limits must be multiples of 100; the RDS bootstrap granted membership too early and then locked the master user to IAM-only login (fallback added); real SQS redrives events after five immediate retries (visibility timeout 0 worked only in the emulator): a 30 s visibility timeout is now used in cloud mode, and the DLQ is redriven to the source queue.

## Evidence to capture manually (the deployment owner)

AWS console screenshots cannot be produced by the tooling used here. Capture: VPC resource map (subnets, route tables, NAT), network ACLs, security groups, ALB listeners and target health, ECS cluster with 12 running services, one service's autoscaling policy, ECR repositories, RDS instance (private, IAM authentication enabled), DynamoDB table, EventBridge bus and rule, SQS queues and DLQs, Lambda functions (event processor and the Web Function endpoint), Secrets Manager (names only), CloudWatch dashboard and alarms, and the Billing page. Do not capture secrets, account ids or the signing secret page.

## Infrastructure and security explanation

**Network.** One VPC (10.30.0.0/16) over two availability zones with three subnet tiers. Public subnets hold only the ALB and the NAT gateway. Application subnets hold all Fargate tasks and the event Lambda and reach the internet only through the NAT gateway (container image pulls and AWS APIs) and the S3 and DynamoDB gateway endpoints. Data subnets hold RDS and have no route off the VPC. Three stateless network ACLs (one per tier) list the ports and ephemeral return ranges; five security groups restrict the stateful path: only the ALB group accepts internet traffic (443; 80 redirects), only the ALB group reaches the service ports 8001-8006, only the service and Lambda groups reach RDS on 5432.

**Identity.** Every workload has its own task role and execution role with named actions on named resources (no wildcard actions). Services log in to RDS with short-lived IAM tokens; application database roles have no password. RDS is private, encrypted and TLS-only. The JWT signing key, the partner master key and the RDS-managed master secret live in Secrets Manager and are injected at task start; none is in Git, in Terraform variables checked into the repository or in logs.

**Edge.** Browsers reach the SvelteKit server on the AWS-managed Lambda Web Function endpoint (publicly trusted certificate, `ApplicationManaged` authentication: the application decides who is signed in). The application enforces an HttpOnly, Secure session cookie, a CSRF origin check, per-route authorization and tenant isolation (row-level security in PostgreSQL, key construction in DynamoDB). The server calls the ALB over HTTPS and trusts only the project CA with host-name verification. The S3 frontend bucket is private. There is no WAF and no CDN (see the disclosure above); the endpoint has a rate ceiling (100 rps) and an environment cap (4).

**Events.** Services write outbox rows in the same transaction as state changes. Relays publish to EventBridge (partner events) or SQS (analytics); the Lambda normalises partner events into PostgreSQL; the analytics consumer builds an idempotent DynamoDB projection. Failures end in DLQs (processor DLQ, analytics DLQ) with alarms. At the last check all queues and DLQs were empty.

**Operations and cost control.** Everything is tagged `Project=habitloop`; logs, a dashboard and alarms are in CloudWatch; the stack is temporary and removed with `terraform destroy` by the stated deadline.


## Console observations reconciled with the design (verified 2026-11-29)

| Observation | Explanation (verified unless marked) |
|---|---|
| S3 frontend bucket has zero objects | Expected in direct mode: the bucket is provisioned for the CloudFront variant (private, encrypted, all public access blocked) but the SvelteKit server on the Web Function serves the static assets from its own package. It is not in the request path. **Static hosting on S3 behind CloudFront is therefore not demonstrated** (same blocker as CloudFront) |
| Lambda Web Function is active and serves the app | Yes; it is the only browser entry point (`ApplicationManaged` authentication) |
| CloudFront support case unassigned | Outstanding external dependency; no workaround is used or claimed |
| ALB reachability warnings on both public subnets | Both public subnets are in different AZs, share a route table with a default route to the Internet Gateway, and the NACL allows 80/443 and ephemeral ports inbound; 443 and 8001-8006 outbound. Application paths and target health work, so the warning is not an outage. Its exact cause is **not confirmed** (the warning text was not captured) |
| ALB terminates TLS, targets use HTTP | By design: HTTPS (TLS 1.3 policy, project-CA certificate) from clients to the ALB; plain HTTP on ports 8001-8006 only inside the VPC, restricted by security group to the ALB. End-to-end TLS to the tasks is a documented limitation |
| RDS is Single-AZ | By design for cost: Multi-AZ false, 1-day backup, no deletion protection. Not highly available; a limitation of the demo deployment |
| SQS analytics queue and both DLQs are empty | Verified (0 available, 0 in flight) |
| Two Web Function log groups never expire | `/aws/lambda/web/habitloop-frontend` and `/aws/lambda/web/habitloop-frontend.local` have no retention (created by the Web Function service, not by Terraform). They are included in the teardown residual checklist and must be deleted manually if `terraform destroy` leaves them |

### Monitoring coverage (updated 2026-11-29; details in [OBSERVABILITY.md](OBSERVABILITY.md))

* **Alarms (16 custom plus 20 autoscaling):** ALB 5xx, p95 latency, per-service unhealthy hosts, authentication failures (log metric filter), analytics queue age and depth, both DLQs, event-processor Lambda errors, ECS service task failure, RDS CPU.
* **Metrics:** AWS/ApplicationELB, ECS, RDS, SQS, Lambda, the custom `HabitLoop` namespace and the derived `HabitLoop/Derived AuthFailures`. Container Insights is off.
* **Logs:** JSON logs per service (7-day retention), Lambda logs, ECS task-failure events; the two Web Function log groups have no expiry (teardown checklist).
* **Notification delivery:** all alarm actions publish to SNS topic `habitloop-alerts`; the owner's personal e-mail subscription is confirmed; the channel and the alarm-to-SNS action path were verified with two controlled tests (see OBSERVABILITY.md); inbox receipt is owner-confirmed.
* **Not verified:** a real alarm firing (no incident was provoked) and the ALB reachability console warning.
