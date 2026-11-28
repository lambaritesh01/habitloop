# One-shot database initialisation (run with `aws ecs run-task`, NOT an always-on service):
#   1. scripts/deploy/rds_bootstrap.py: IAM-authentication variant of infra/db/bootstrap.sql, run as the RDS master user
#      (its RDS-managed secret is read once), creating the 11 roles WITHOUT passwords (GRANT rds_iam) and the schemas;
#   2. the Alembic migrations of the five services, run as the `migrator` role with a signed IAM token.
# Idempotent. Unverified against RDS until the first deployment (decision D7).

resource "aws_cloudwatch_log_group" "dbinit" {
  name              = "/habitloop/db-init"
  retention_in_days = var.log_retention_days
}

resource "aws_iam_role" "dbinit_exec" {
  name               = "${var.name}-exec-db-init"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
}

data "aws_iam_policy_document" "dbinit_exec" {
  statement {
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }
  statement {
    actions   = ["ecr:BatchGetImage", "ecr:GetDownloadUrlForLayer"]
    resources = [aws_ecr_repository.repo["pipeline"].arn]
  }
  statement {
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.dbinit.arn}:*"]
  }
}

resource "aws_iam_role_policy" "dbinit_exec" {
  name   = "exec"
  role   = aws_iam_role.dbinit_exec.id
  policy = data.aws_iam_policy_document.dbinit_exec.json
}

resource "aws_iam_role" "dbinit_task" {
  name               = "${var.name}-task-db-init"
  assume_role_policy = data.aws_iam_policy_document.ecs_tasks_assume.json
}

data "aws_iam_policy_document" "dbinit_task" {
  statement {
    actions   = ["secretsmanager:GetSecretValue"]
    resources = [aws_db_instance.main.master_user_secret[0].secret_arn]
  }
  statement {
    actions   = ["rds-db:connect"]
    resources = [for r in ["habitloop_admin", "migrator", "svc_activity", "svc_scheduler"] : "arn:${local.partition}:rds-db:${var.region}:${local.account_id}:dbuser:${aws_db_instance.main.resource_id}/${r}"]
  }
}

resource "aws_iam_role_policy" "dbinit_task" {
  name   = "task"
  role   = aws_iam_role.dbinit_task.id
  policy = data.aws_iam_policy_document.dbinit_task.json
}

resource "aws_ecs_task_definition" "dbinit" {
  family                   = "${var.name}-db-init"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = var.task_cpu
  memory                   = var.task_memory
  execution_role_arn       = aws_iam_role.dbinit_exec.arn
  task_role_arn            = aws_iam_role.dbinit_task.arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }

  container_definitions = jsonencode([{
    name                   = "db-init"
    image                  = "${aws_ecr_repository.repo["pipeline"].repository_url}:${local.pipeline_tag}"
    essential              = true
    readonlyRootFilesystem = true
    command = ["sh", "-c", join(" && ", [
      "python /app/scripts/deploy/rds_bootstrap.py",
      "for s in user activity challenge integration recommendation; do alembic -c /app/services/$s/alembic.ini upgrade head || exit 1; done",
    ])]
    environment = [
      { name = "HL_ENV", value = "aws" },
      { name = "HL_ALLOW_AWS_RUNTIME", value = "1" },
      { name = "AWS_REGION", value = var.region },
      { name = "HL_DB_IAM_AUTH", value = "1" },
      { name = "HL_RDS_HOST", value = aws_db_instance.main.address },
      { name = "HL_RDS_MASTER_SECRET_ARN", value = aws_db_instance.main.master_user_secret[0].secret_arn },
      { name = "HL_MIGRATOR_DB_URL", value = "postgresql+psycopg://migrator@${aws_db_instance.main.address}:5432/habitloop" },
    ]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.dbinit.name
        awslogs-region        = var.region
        awslogs-stream-prefix = "db-init"
      }
    }
  }])
}

# One-shot synthetic-history seeder for the cloud walkthrough (run with `aws ecs run-task`). It uses the same injected-clock
# mechanism as locally: habits and logs are created ONLY through the public Activity API in process with an injected clock,
# the user is authenticated through the public User API behind the ALB (pinned project CA), and the database role passwords
# do not exist (IAM tokens). No recommendation is created here; the Recommendation Service derives it from the projection.
resource "aws_ecs_task_definition" "seed" {
  family                   = "${var.name}-seed"
  requires_compatibilities = ["FARGATE"]
  network_mode             = "awsvpc"
  cpu                      = 512
  memory                   = 1024
  execution_role_arn       = aws_iam_role.dbinit_exec.arn
  task_role_arn            = aws_iam_role.dbinit_task.arn

  runtime_platform {
    operating_system_family = "LINUX"
    cpu_architecture        = "X86_64"
  }

  container_definitions = jsonencode([{
    name                   = "seed"
    image                  = "${aws_ecr_repository.repo["pipeline"].repository_url}:${local.pipeline_tag}"
    essential              = true
    readonlyRootFilesystem = false
    command = ["sh", "-c", join(" && ", [
      "printf '%s' \"$HL_BACKEND_CA_PEM\" > /tmp/ca.pem",
      "HL_API_CA=/tmp/ca.pem python /app/scripts/dev/seed_history.py --habit-name \"$HL_SEED_HABIT\"",
    ])]
    environment = [
      { name = "HL_ENV", value = "aws" },
      { name = "HL_ALLOW_AWS_RUNTIME", value = "1" },
      { name = "AWS_REGION", value = var.region },
      { name = "HL_DB_IAM_AUTH", value = "1" },
      { name = "HL_PG_HOST", value = aws_db_instance.main.address },
      { name = "HL_PG_PORT", value = "5432" },
      { name = "HL_USER_API", value = "${local.alb_base}/api/user/v1" },
      { name = "HL_BACKEND_CA_PEM", value = tls_self_signed_cert.ca.cert_pem },
      { name = "HL_SEED_HABIT", value = "Evening walk" },
    ]
    logConfiguration = {
      logDriver = "awslogs"
      options = {
        awslogs-group         = aws_cloudwatch_log_group.dbinit.name
        awslogs-region        = var.region
        awslogs-stream-prefix = "seed"
      }
    }
  }])
}
