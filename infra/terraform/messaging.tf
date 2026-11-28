# EventBridge bus, SQS and the partner-event Lambda (doc 05 section 4).
#
# Deviations from doc 05 that follow the IMPLEMENTED pipeline (not a redesign):
#  * the Challenge Service is fed by the Activity relay straight into its inbox tables (as implemented and verified
#    locally), so only the analytics fan-out uses SQS here; there is no challenge queue;
#  * the occurrence scheduler is the existing `hl_activity.maintenance` loop, run as a small Fargate service (see ecs.tf),
#    not a second Lambda.

resource "aws_cloudwatch_event_bus" "main" {
  name = "${var.name}-bus"
}

# ---- SQS: analytics fan-out with a dead-letter queue after five receives -------------------------------------------------
resource "aws_sqs_queue" "analytics_dlq" {
  name                      = "${var.name}-analytics-dlq"
  message_retention_seconds = 1209600
  sqs_managed_sse_enabled   = true
}

resource "aws_sqs_queue" "analytics" {
  name                       = "${var.name}-analytics-queue"
  visibility_timeout_seconds = 60
  sqs_managed_sse_enabled    = true
  redrive_policy = jsonencode({
    deadLetterTargetArn = aws_sqs_queue.analytics_dlq.arn
    maxReceiveCount     = 5
  })
}

resource "aws_sqs_queue" "processor_dlq" {
  name                      = "${var.name}-processor-dlq"
  message_retention_seconds = 1209600
  sqs_managed_sse_enabled   = true
}

resource "aws_cloudwatch_event_rule" "activity_to_analytics" {
  name           = "${var.name}-activity-to-analytics"
  event_bus_name = aws_cloudwatch_event_bus.main.name
  event_pattern = jsonencode({
    source      = ["habitloop.activity", "habitloop.challenge"]
    detail-type = [{ prefix = "" }]
  })
}

resource "aws_cloudwatch_event_target" "analytics_queue" {
  rule           = aws_cloudwatch_event_rule.activity_to_analytics.name
  event_bus_name = aws_cloudwatch_event_bus.main.name
  arn            = aws_sqs_queue.analytics.arn
}

data "aws_iam_policy_document" "analytics_queue" {
  statement {
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.analytics.arn]
    principals {
      type        = "Service"
      identifiers = ["events.amazonaws.com"]
    }
    condition {
      test     = "ArnEquals"
      variable = "aws:SourceArn"
      values   = [aws_cloudwatch_event_rule.activity_to_analytics.arn]
    }
  }
}

resource "aws_sqs_queue_policy" "analytics" {
  queue_url = aws_sqs_queue.analytics.id
  policy    = data.aws_iam_policy_document.analytics_queue.json
}

# ---- partner events: EventBridge -> Lambda (mandated by the assignment) -------------------------------------------------
resource "aws_s3_bucket" "artifacts" {
  bucket_prefix = "${var.name}-artifacts-"
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "artifacts" {
  bucket                  = aws_s3_bucket.artifacts.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_cloudwatch_log_group" "lambda_processor" {
  name              = "/aws/lambda/${var.name}-event-processor"
  retention_in_days = var.log_retention_days
}

resource "aws_lambda_function" "processor" {
  function_name = "${var.name}-event-processor"
  role          = aws_iam_role.lambda_processor.arn
  runtime       = "python3.14" # a python3.14 Lambda was verified on this account in Phase 1
  handler       = "hl_integration.lambda_handler.handler"
  s3_bucket     = aws_s3_bucket.artifacts.id
  s3_key        = var.lambda_package_bucket_key
  memory_size   = 256
  timeout       = 30

  vpc_config {
    subnet_ids         = aws_subnet.app[*].id
    security_group_ids = [aws_security_group.lambda.id]
  }

  environment {
    variables = {
      HL_ENV                       = "aws"
      HL_ALLOW_AWS_RUNTIME         = "1"
      HL_DB_IAM_AUTH               = "1"
      HL_INTEGRATION_WORKER_DB_URL = "postgresql+psycopg://svc_integration_worker@${aws_db_instance.main.address}:5432/habitloop"
    }
  }

  depends_on = [aws_cloudwatch_log_group.lambda_processor]
}

resource "aws_cloudwatch_event_rule" "partner_events" {
  name           = "${var.name}-partner-events"
  event_bus_name = aws_cloudwatch_event_bus.main.name
  event_pattern = jsonencode({
    source      = ["habitloop.integration"]
    detail-type = ["integration.event.received"]
  })
}

resource "aws_cloudwatch_event_target" "processor" {
  rule           = aws_cloudwatch_event_rule.partner_events.name
  event_bus_name = aws_cloudwatch_event_bus.main.name
  arn            = aws_lambda_function.processor.arn

  retry_policy {
    maximum_retry_attempts       = 3
    maximum_event_age_in_seconds = 3600
  }
  dead_letter_config { arn = aws_sqs_queue.processor_dlq.arn }
}

resource "aws_lambda_permission" "events_invoke_processor" {
  statement_id  = "AllowEventBridge"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.processor.function_name
  principal     = "events.amazonaws.com"
  source_arn    = aws_cloudwatch_event_rule.partner_events.arn
}

data "aws_iam_policy_document" "processor_dlq" {
  statement {
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.processor_dlq.arn]
    principals {
      type        = "Service"
      identifiers = ["events.amazonaws.com"]
    }
    condition {
      test     = "ArnEquals"
      variable = "aws:SourceArn"
      values   = [aws_cloudwatch_event_rule.partner_events.arn]
    }
  }
}

resource "aws_sqs_queue_policy" "processor_dlq" {
  queue_url = aws_sqs_queue.processor_dlq.id
  policy    = data.aws_iam_policy_document.processor_dlq.json
}

# Lambda's own asynchronous retries (EventBridge invokes the function asynchronously): two retries by default; the event is
# kept at most one hour, and an event that still fails goes to the processor DLQ (on-failure destination). This is a second,
# independent layer behind the EventBridge target retry policy and the target DLQ above (current AWS documentation).
resource "aws_lambda_function_event_invoke_config" "processor" {
  function_name                = aws_lambda_function.processor.function_name
  maximum_retry_attempts       = 2
  maximum_event_age_in_seconds = 3600

  destination_config {
    on_failure {
      destination = aws_sqs_queue.processor_dlq.arn
    }
  }
}

# Lambda Web Functions read their code from a VERSIONED bucket whose policy lets the Lambda service principal read the
# object (both found by smoke test S1 against the real service).
resource "aws_s3_bucket_versioning" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id
  versioning_configuration { status = "Enabled" }
}

data "aws_iam_policy_document" "artifacts_lambda" {
  statement {
    actions   = ["s3:GetObject", "s3:GetObjectVersion"]
    resources = ["${aws_s3_bucket.artifacts.arn}/lambda/*"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

resource "aws_s3_bucket_policy" "artifacts" {
  bucket = aws_s3_bucket.artifacts.id
  policy = data.aws_iam_policy_document.artifacts_lambda.json
}
