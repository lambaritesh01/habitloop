# Deployed AWS architecture (direct mode) and what is still outstanding

**Status:** HabitLoop was deployed to a personal AWS account (us-east-1) with Terraform and validated over real HTTPS, API and form POSTs. The deployed environment is temporary (seven-day lifetime) and is torn down afterwards; account identifiers, the application URL and billing details are kept out of this repository.

## CloudFront is NOT part of this deployment (disclosure)

CloudFront distribution creation is refused by AWS on the personal account until the account is verified through an AWS Support case (error `Your account must be verified before you can add new CloudFront resources`). The mandatory CloudFront requirement is therefore **outstanding**. To keep the submission moving, the frontend runs in `frontend_mode = "direct"`: the AWS-managed regional HTTPS endpoint of a Lambda Web Function (TLS terminated by AWS, certificate publicly trusted) with `ApplicationManaged` authentication, i.e. Lambda does not authenticate requests and the SvelteKit application does. **A regional endpoint is not equivalent to a CDN**: there is no edge caching, no global distribution, no WAF association (the endpoint does not support it) and no origin shielding. Protection is the application (HttpOnly Secure session cookie, CSRF origin check, hook-enforced authorization), an endpoint rate ceiling of 100 requests per second, and a cap of 4 execution environments. The original CloudFront architecture stays in Terraform as `frontend_mode = "cloudfront"`; switching back needs only that variable (plus verification of the account) and re-applying.

## Deployed architecture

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
