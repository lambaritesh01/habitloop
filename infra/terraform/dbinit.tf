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
    resources = ["arn:${local.partition}:rds-db:${var.region}:${local.account_id}:dbuser:${aws_db_instance.main.resource_id}/migrator"]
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
    image                  = "${aws_ecr_repository.repo["pipeline"].repository_url}:${var.image_tag}"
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
