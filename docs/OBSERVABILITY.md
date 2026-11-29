# Observability: logs, metrics, alarms and alert delivery (AWS deployment)

Everything here is defined in `infra/terraform/observability.tf` and `infra/terraform/observability_alarms.tf` and was applied to the temporary AWS deployment on 2026-11-29. The signals reuse existing CloudWatch, ALB, ECS, SQS and application metrics; no application code was changed.

## Signals and what covers them

| Required signal | Source | Alarm (all notify the SNS topic `habitloop-alerts`) | Threshold and reasoning |
|---|---|---|---|
| API latency | ALB `AWS/ApplicationELB TargetResponseTime` (load-balancer level, p95) | `habitloop-alb-latency-p95` | p95 above 1 s in 3 of 5 one-minute periods. The CRUD-style APIs normally answer in tens of milliseconds; 3 of 5 avoids alerting on one slow request or a cold start. Missing data (no traffic) is not a breach |
| API failures | ALB `HTTPCode_Target_5XX_Count` | `habitloop-alb-5xx` (existing) | 5 or more 5xx in 5 minutes |
| Unhealthy targets | ALB `UnHealthyHostCount` per target group | `habitloop-<service>-unhealthy` x6 (existing) | at least 1 unhealthy host for 3 minutes |
| Authentication failures | The services write an EMF line with `"AuthFailure": 1` (reason is an EMF dimension, so a direct alarm would need one per reason). A **log metric filter** (`{ $.AuthFailure = 1 }`) on the six API log groups produces ONE counter `HabitLoop/Derived AuthFailures` | `habitloop-auth-failures` | 10 or more failures in 5 minutes: above ordinary typos (the User service also locks accounts), low enough to flag credential stuffing or a broken client. No failures is not a breach |
| Main analytics queue backlog (age and depth) | SQS `ApproximateAgeOfOldestMessage` and `ApproximateNumberOfMessagesVisible` on the analytics queue | `habitloop-analytics-queue-age` and `habitloop-analytics-queue-depth` | **age:** older than 300 s for 3 consecutive minutes. **depth:** 50 or more visible messages in 5 of 5 consecutive one-minute periods (the consumer keeps the queue near zero, so a sustained pile-up means it is not keeping up; depth catches a burst of young messages that age would miss; no data is not a breach). The consumer polls continuously, so the oldest message should be seconds old; age (not depth) shows a stuck or stopped consumer |
| Dead-letter queue backlog | SQS `ApproximateNumberOfMessagesVisible` on both DLQs | `habitloop-analytics-dlq-not-empty`, `habitloop-processor-dlq-not-empty` (existing) | any message |
| Event-processor failures | Lambda `Errors` | `habitloop-processor-errors` (existing) | 1 or more in 5 minutes |
| Database load | RDS `CPUUtilization` | `habitloop-rds-cpu` (existing) | 80 % for 10 minutes |
| Unexpected task failure (restarts) | ECS `Task State Change` events matched by an EventBridge rule, counted by the alarm on `AWS/Events TriggeredRules` | `habitloop-ecs-task-failure` (rule `habitloop-ecs-task-failure`; matching events also written to log group `/aws/events/habitloop-ecs-task-failures`) | at least one event in a minute |

**What counts as a task failure.** The rule matches only tasks that belong to a service (`group` starts with `service:`) and stopped with `stopCode` = `EssentialContainerExited` (the container crashed or exited) or `TaskFailedToStart`. Normal autoscaling scale-in, deployments and rollbacks stop tasks with `ServiceSchedulerInitiated` or `UserInitiated`, and one-shot tasks (`db-init`, `seed`) are not in a service group, so none of those match. This is therefore a task-failure signal; it is **not** a desired-count metric and it is not a container-restart counter (ECS replaces a failed task rather than restarting it in place). Container Insights is off (cost), so there is no per-container restart metric.

The pattern was tested with `events test-event-pattern`: a crashed service task matched; a scale-in (`ServiceSchedulerInitiated`) and a one-shot seed task did not. The metric filter was tested with `logs test-metric-filter` against a sample failure line and a success line (only the failure matched).

## Logs, dashboard, retention

* JSON logs per service in `/habitloop/<service>` (7-day retention), Lambda logs, and the task-failure event log. The two log groups that Lambda Web Functions create (`/aws/lambda/web/habitloop-frontend` and `.local`) are created by the service without an expiry and are part of the teardown residual checklist.
* Dashboard `habitloop`: ALB requests and 5xx, ECS CPU per service, queue depths, RDS, p95 latency, analytics queue age with auth failures, and an alarm-status widget.
* Custom `HabitLoop` metrics (AuthSuccess, AuthorizationDenied, IngestRejected, DependencyError, EventApplied, ProjectionLagSeconds, ...) come from the application's EMF logging.

## Alert delivery (verified 2026-11-29)

All 16 custom alarms publish to SNS topic `habitloop-alerts`. An e-mail subscription to the owner's personal address was added through Terraform and **confirmed by the owner** (topic attributes: 1 confirmed, 0 pending). Two controlled tests were run; they test different things:

1. **Notification-channel test:** a message published directly to the topic (not an alarm). SNS accepted it (MessageId returned). This proves the subscription and topic accept and route a message.
2. **Alarm-to-notification test:** `set-alarm-state` forced the `habitloop-analytics-queue-age` alarm to ALARM with a reason stating it was a controlled test; CloudWatch recorded `StateUpdate OK -> ALARM` and `Action: Successfully executed action ... habitloop-alerts`, then the alarm returned to OK on its own because the real metric stayed healthy. The owner confirmed receipt of the direct channel-test e-mail and of the CloudWatch ALARM e-mail (so CloudWatch to SNS to the personal inbox is verified end to end through the controlled test); receipt of the OK recovery e-mail is unconfirmed. It does not prove that the underlying metric would breach in a real incident.

Not verified: receipt of the OK recovery e-mail, and no real fault was injected. No outage or traffic was generated. The depth alarm was added afterwards and was NOT part of the notification tests (it uses the same SNS action as the others).

## Cost

Four additional alarms, one derived custom metric and one small log group: well below USD 1 for the remaining lifetime of the temporary stack (AWS prices: standard alarms about USD 0.10 per month each, custom metric USD 0.30 per month, prorated).

## Not covered / limitations

* No alarm on service restarts beyond the task-failure rule; no Container Insights; no distributed tracing.
* Latency is measured at the load balancer (the Web Function endpoint is not instrumented separately).
* The alarms were created in `INSUFFICIENT_DATA` and moved to `OK`; a real firing was not provoked. Notification and alarm-action paths were verified by the two controlled tests above; inbox receipt is owner-confirmed only.
* There is no container **restart counter**: the ECS rule detects failed or crashed service tasks, which ECS replaces rather than restarts in place.
