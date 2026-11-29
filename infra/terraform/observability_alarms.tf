# Additional alarms that close the observability gaps found in the final readiness audit (report 34): request latency,
# authentication failures, main analytics queue backlog and unexpected ECS task failures. They reuse existing signals:
# the ALB TargetResponseTime metric, the EMF `AuthFailure` log lines the services already write, the SQS queue age and the
# ECS task state-change events. All alarms notify the existing SNS topic. No application or data resource is touched.

# --- Request latency: p95 of the target response time across the load balancer ---------------------------------
# 1 s is generous for these CRUD-style APIs (typical p95 is tens of milliseconds); 3 of 5 one-minute periods avoids paging
# on a single slow request or a cold start. No traffic is not a breach.
resource "aws_cloudwatch_metric_alarm" "alb_latency_p95" {
  alarm_name          = "${var.name}-alb-latency-p95"
  alarm_description   = "p95 target response time above 1 s in 3 of 5 minutes"
  namespace           = "AWS/ApplicationELB"
  metric_name         = "TargetResponseTime"
  dimensions          = { LoadBalancer = aws_lb.main.arn_suffix }
  extended_statistic  = "p95"
  period              = 60
  evaluation_periods  = 5
  datapoints_to_alarm = 3
  threshold           = 1
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

# --- Authentication failures: login failures and rejected tokens ----------------------------------------------
# The services emit an EMF line with `"AuthFailure": 1` (reason is a dimension of the EMF metric, which would need one
# alarm per reason). A metric filter on the structured log line produces ONE low-cardinality counter across the six APIs.
resource "aws_cloudwatch_log_metric_filter" "auth_failures" {
  for_each       = local.services
  name           = "${var.name}-${each.key}-auth-failures"
  log_group_name = aws_cloudwatch_log_group.workload[each.key].name
  pattern        = "{ $.AuthFailure = 1 }"

  metric_transformation {
    name      = "AuthFailures"
    namespace = "HabitLoop/Derived"
    value     = "1"
  }
}

# 10 failures in five minutes is above ordinary typos (the User service already locks an account after repeated failures)
# and flags credential stuffing or a broken client.
resource "aws_cloudwatch_metric_alarm" "auth_failures" {
  alarm_name          = "${var.name}-auth-failures"
  alarm_description   = "10 or more authentication failures (login or token) in 5 minutes"
  namespace           = "HabitLoop/Derived"
  metric_name         = "AuthFailures"
  statistic           = "Sum"
  period              = 300
  evaluation_periods  = 1
  threshold           = 10
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

# --- Main analytics queue backlog -----------------------------------------------------------------------------
# The consumer polls continuously, so the oldest message should be seconds old. Age (not depth) is the signal that the
# consumer is stuck or down; 5 minutes for 3 consecutive minutes is far above normal. The DLQs already have their own alarms.
resource "aws_cloudwatch_metric_alarm" "analytics_queue_age" {
  alarm_name          = "${var.name}-analytics-queue-age"
  alarm_description   = "Oldest message in the analytics queue older than 5 minutes for 3 minutes (consumer stuck or down)"
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateAgeOfOldestMessage"
  dimensions          = { QueueName = aws_sqs_queue.analytics.name }
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 3
  threshold           = 300
  comparison_operator = "GreaterThanThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

# Depth complements age: a burst of events can pile up (many messages, still young) before any message is old. The consumer
# normally keeps the queue near zero, so 50 visible messages sustained for 5 consecutive minutes means it is not keeping up.
# Five one-minute periods all breaching avoids alerting on a short burst; no data is not a breach.
resource "aws_cloudwatch_metric_alarm" "analytics_queue_depth" {
  alarm_name          = "${var.name}-analytics-queue-depth"
  alarm_description   = "50 or more messages waiting in the analytics queue for 5 consecutive minutes (consumer not keeping up)"
  namespace           = "AWS/SQS"
  metric_name         = "ApproximateNumberOfMessagesVisible"
  dimensions          = { QueueName = aws_sqs_queue.analytics.name }
  statistic           = "Maximum"
  period              = 60
  evaluation_periods  = 5
  datapoints_to_alarm = 5
  threshold           = 50
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}

# --- Unexpected ECS task failure -------------------------------------------------------------------------------
# ECS emits "ECS Task State Change" events. Only service tasks that stop with stopCode EssentialContainerExited (the
# container crashed or exited) or TaskFailedToStart count. Normal scale-in, deployments and rollbacks stop tasks with
# stopCode ServiceSchedulerInitiated (or UserInitiated) and one-shot tasks (db-init, seed) are not in a "service:" group,
# so none of those match. This is a task-failure signal, not a desired-count metric.
resource "aws_cloudwatch_event_rule" "ecs_task_failure" {
  name        = "${var.name}-ecs-task-failure"
  description = "A service task stopped because its container crashed or it failed to start"
  event_pattern = jsonencode({
    source        = ["aws.ecs"]
    "detail-type" = ["ECS Task State Change"]
    detail = {
      clusterArn = [aws_ecs_cluster.main.arn]
      lastStatus = ["STOPPED"]
      stopCode   = ["EssentialContainerExited", "TaskFailedToStart"]
      group      = [{ prefix = "service:" }]
    }
  })
}

# The matching event (reason, container exit code, service) is kept for diagnosis; it is also what the alarm counts.
resource "aws_cloudwatch_log_group" "ecs_task_events" {
  name              = "/aws/events/${var.name}-ecs-task-failures"
  retention_in_days = var.log_retention_days
}

data "aws_iam_policy_document" "events_to_logs" {
  statement {
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.ecs_task_events.arn}:*"]
    principals {
      type        = "Service"
      identifiers = ["events.amazonaws.com", "delivery.logs.amazonaws.com"]
    }
  }
}

resource "aws_cloudwatch_log_resource_policy" "events_to_logs" {
  policy_name     = "${var.name}-events-to-logs"
  policy_document = data.aws_iam_policy_document.events_to_logs.json
}

resource "aws_cloudwatch_event_target" "ecs_task_failure_logs" {
  rule = aws_cloudwatch_event_rule.ecs_task_failure.name
  arn  = aws_cloudwatch_log_group.ecs_task_events.arn
}

resource "aws_cloudwatch_metric_alarm" "ecs_task_failure" {
  alarm_name          = "${var.name}-ecs-task-failure"
  alarm_description   = "A service task crashed or failed to start (not scaling or deployment); details in the /aws/events log group"
  namespace           = "AWS/Events"
  metric_name         = "TriggeredRules"
  dimensions          = { RuleName = aws_cloudwatch_event_rule.ecs_task_failure.name }
  statistic           = "Sum"
  period              = 60
  evaluation_periods  = 1
  threshold           = 1
  comparison_operator = "GreaterThanOrEqualToThreshold"
  treat_missing_data  = "notBreaching"
  alarm_actions       = [aws_sns_topic.alerts.arn]
}
