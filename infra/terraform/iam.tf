# Least-privilege IAM (doc 07 section 9): one execution role and one task role per ECS workload, plus the Lambda roles.
# No wildcard actions and no wildcard resources except where the AWS API cannot be scoped (ecr:GetAuthorizationToken).

data "aws_iam_policy_document" "ecs_tasks_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ecs-tasks.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account_id]
    }
  }
}

data "aws_iam_policy_document" "lambda_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

# ---- execution roles (image pull, logs, the secrets the container needs) ----------------------------------------------
resource "aws_iam_role" "exec" {
  for_each           = local.workloads
  name               = "${var.name}-exec-${each.key}"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
}

data "aws_iam_policy_document" "exec" {
  for_each = local.workloads

  statement {
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"] # not resource-scopable
  }
  statement {
    actions   = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
    resources = [aws_ecr_repository.repo[each.value.repo].arn]
  }
  statement {
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.workload[each.key].arn}:*"]
  }
  dynamic "statement" {
    for_each = each.key == "user" ? [aws_secretsmanager_secret.jwt_private.arn] : each.key == "integration" ? [aws_secretsmanager_secret.partner_master.arn] : []
    content {
      actions   = ["secretsmanager:GetSecretValue"]
      resources = [statement.value]
    }
  }
}

resource "aws_iam_role_policy" "exec" {
  for_each = local.workloads
  name     = "exec"
  role     = aws_iam_role.exec[each.key].id
  policy   = data.aws_iam_policy_document.exec[each.key].json
}

# ---- task roles (what the application code may do) ---------------------------------------------------------------------
resource "aws_iam_role" "task" {
  for_each           = local.workloads
  name               = "${var.name}-task-${each.key}"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
}

locals {
  # database role each workload connects as (RDS IAM authentication)
  db_roles = {
    user                = ["svc_user"]
    activity            = ["svc_activity"]
    challenge           = ["svc_challenge"]
    integration         = ["svc_integration"]
    recommendation      = ["svc_recommendation"]
    "integration-relay" = ["svc_relay", "svc_integration_worker"]
    relay               = ["svc_relay"]
    worker              = ["svc_challenge_worker"]
    "challenge-relay"   = ["svc_relay"]
    scheduler           = ["svc_scheduler"]
  }
  publishers = toset(["integration-relay", "relay", "challenge-relay"])
}

data "aws_iam_policy_document" "task" {
  for_each = local.workloads

  dynamic "statement" {
    for_each = contains(keys(local.db_roles), each.key) ? [1] : []
    content {
      actions   = ["rds-db:connect"]
      resources = [for r in local.db_roles[each.key] : "arn:${local.partition}:rds-db:${var.region}:${local.account_id}:dbuser:${aws_db_instance.main.resource_id}/${r}"]
    }
  }
  dynamic "statement" {
    for_each = contains(local.publishers, each.key) ? [1] : []
    content {
      actions   = ["events:PutEvents"]
      resources = [aws_cloudwatch_event_bus.main.arn]
    }
  }
  dynamic "statement" {
    for_each = contains(["relay", "challenge-relay"], each.key) ? [1] : []
    content {
      actions   = ["sqs:SendMessage", "sqs:GetQueueAttributes"]
      resources = [aws_sqs_queue.analytics.arn]
    }
  }
  dynamic "statement" {
    for_each = each.key == "analytics-consumer" ? [1] : []
    content {
      actions   = ["sqs:ReceiveMessage", "sqs:DeleteMessage", "sqs:GetQueueAttributes", "sqs:ChangeMessageVisibility"]
      resources = [aws_sqs_queue.analytics.arn]
    }
  }
  dynamic "statement" {
    for_each = contains(["analytics", "analytics-consumer"], each.key) ? [1] : []
    content {
      actions   = ["dynamodb:DescribeTable", "dynamodb:GetItem", "dynamodb:Query", "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:BatchGetItem", "dynamodb:TransactWriteItems"]
      resources = [aws_dynamodb_table.analytics.arn, "${aws_dynamodb_table.analytics.arn}/index/*"]
    }
  }
  # every role needs at least one statement; this harmless read keeps roles without other needs valid
  statement {
    actions   = ["sts:GetCallerIdentity"]
    resources = ["*"]
  }
}

resource "aws_iam_role_policy" "task" {
  for_each = local.workloads
  name     = "task"
  role     = aws_iam_role.task[each.key].id
  policy   = data.aws_iam_policy_document.task[each.key].json
}

# ---- Lambda: partner-event processor ----------------------------------------------------------------------------------
resource "aws_iam_role" "lambda_processor" {
  name               = "${var.name}-lambda-processor"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

data "aws_iam_policy_document" "lambda_processor" {
  statement {
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.lambda_processor.arn}:*"]
  }
  statement {
    actions   = ["ec2:CreateNetworkInterface", "ec2:DescribeNetworkInterfaces", "ec2:DeleteNetworkInterface"]
    resources = ["*"] # required by VPC-attached Lambda; cannot be scoped
  }
  statement {
    actions   = ["rds-db:connect"]
    resources = ["arn:${local.partition}:rds-db:${var.region}:${local.account_id}:dbuser:${aws_db_instance.main.resource_id}/svc_integration_worker"]
  }
  statement {
    actions   = ["sqs:SendMessage"]
    resources = [aws_sqs_queue.processor_dlq.arn] # Lambda on-failure destination
  }
}

resource "aws_iam_role_policy" "lambda_processor" {
  name   = "processor"
  role   = aws_iam_role.lambda_processor.id
  policy = data.aws_iam_policy_document.lambda_processor.json
}

# ---- Lambda: SvelteKit server (logs only) ----------------------------------------------------------------------------
resource "aws_iam_role" "lambda_frontend" {
  name               = "${var.name}-lambda-frontend"
  assume_role_policy = data.aws_iam_policy_document.lambda_assume.json
}

resource "aws_iam_role_policy_attachment" "lambda_frontend_logs" {
  role       = aws_iam_role.lambda_frontend.name
  policy_arn = "arn:${local.partition}:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}
