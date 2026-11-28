# Data tier: PostgreSQL (RDS), DynamoDB projection, private ECR repositories.

# ---- ECR: one private repository per service plus and the pipeline image ----------------------
locals {
  ecr_repos = toset(concat(keys(local.services), ["pipeline"]))
}

resource "aws_ecr_repository" "repo" {
  for_each             = local.ecr_repos
  name                 = "${var.name}/${each.key}"
  image_tag_mutability = "IMMUTABLE"
  force_delete         = true # teardown must not be blocked by images

  image_scanning_configuration { scan_on_push = true }
  encryption_configuration { encryption_type = "AES256" }
}

resource "aws_ecr_lifecycle_policy" "repo" {
  for_each   = aws_ecr_repository.repo
  repository = each.value.name
  policy = jsonencode({
    rules = [{
      rulePriority = 1
      description  = "keep the last three images"
      selection    = { tagStatus = "any", countType = "imageCountMoreThan", countNumber = 3 }
      action       = { type = "expire" }
    }]
  })
}

# ---- RDS PostgreSQL -------------------------------------------------------------------------------------------------
resource "aws_db_subnet_group" "main" {
  name       = "${var.name}-data"
  subnet_ids = aws_subnet.data[*].id
}

resource "aws_db_parameter_group" "pg" {
  name_prefix = "${var.name}-pg-"
  family      = "postgres${var.db_engine_version}"

  parameter {
    name  = "rds.force_ssl"
    value = "1"
  }
  lifecycle { create_before_destroy = true }
}

resource "aws_db_instance" "main" {
  identifier     = "${var.name}-db"
  engine         = "postgres"
  engine_version = var.db_engine_version
  instance_class = var.db_instance_class

  allocated_storage = 20
  storage_type      = "gp3"
  storage_encrypted = true

  db_name  = "habitloop"
  username = "habitloop_admin"
  # The master password is generated and stored by RDS in Secrets Manager: it never appears in Terraform source.
  manage_master_user_password = true

  iam_database_authentication_enabled = true
  publicly_accessible                 = false
  multi_az                            = false
  db_subnet_group_name                = aws_db_subnet_group.main.name
  vpc_security_group_ids              = [aws_security_group.rds.id]
  parameter_group_name                = aws_db_parameter_group.pg.name

  backup_retention_period    = 1
  auto_minor_version_upgrade = true
  skip_final_snapshot        = true # demo: teardown must be clean (set false for anything real)
  deletion_protection        = false
  apply_immediately          = true
}

# ---- DynamoDB: the analytics projection (keys equal hl_analytics.store) -------------------------------------------------
resource "aws_dynamodb_table" "analytics" {
  name         = "${var.name}-analytics"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "PK"
  range_key    = "SK"

  attribute {
    name = "PK"
    type = "S"
  }
  attribute {
    name = "SK"
    type = "S"
  }
  attribute {
    name = "GSI1PK"
    type = "S"
  }
  attribute {
    name = "GSI1SK"
    type = "S"
  }

  global_secondary_index {
    name            = "GSI1"
    projection_type = "ALL"
    key_schema {
      attribute_name = "GSI1PK"
      key_type       = "HASH"
    }
    key_schema {
      attribute_name = "GSI1SK"
      key_type       = "RANGE"
    }
  }

  server_side_encryption { enabled = true } # AWS-owned key unless a CMK is configured
  point_in_time_recovery { enabled = false }
}
