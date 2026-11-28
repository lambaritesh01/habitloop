# Image build and publication INSIDE the account (decision D6b): no container runtime exists on the development machine,
# the seven hosted-CI attempts are exhausted, and no AWS credential may be stored in GitHub. A CodeBuild project builds
# every image from a source zip that is uploaded to the artifact bucket (`git archive` of the reviewed commit) and pushes
# to ECR with its own role. Nothing leaves the account and no long-lived credential is created.
# Alternatives (see docs/AWS_DEPLOYMENT.md): a manually dispatched workflow with GitHub OIDC (needs a new CI authorisation).
# Unverified: CodeBuild availability on the Free plan and the exact build time (assumed 5 min per image on a small instance).

locals {
  # image name -> Dockerfile (relative to the source root; the build context is always the repository root, except frontend)
  images = {
    user           = "services/user/Dockerfile"
    activity       = "services/activity/Dockerfile"
    challenge      = "services/challenge/Dockerfile"
    integration    = "services/integration/Dockerfile"
    analytics      = "services/analytics/Dockerfile"
    recommendation = "services/recommendation/Dockerfile"
    pipeline       = "local/compose/pipeline.Dockerfile"
  }
}

resource "aws_cloudwatch_log_group" "build" {
  name              = "/habitloop/codebuild"
  retention_in_days = var.log_retention_days
}

data "aws_iam_policy_document" "codebuild_assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["codebuild.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "codebuild" {
  name               = "${var.name}-codebuild"
  assume_role_policy = data.aws_iam_policy_document.codebuild_assume.json
}

data "aws_iam_policy_document" "codebuild" {
  statement {
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }
  statement {
    actions = [
      "ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:CompleteLayerUpload", "ecr:GetDownloadUrlForLayer",
      "ecr:InitiateLayerUpload", "ecr:PutImage", "ecr:UploadLayerPart",
    ]
    resources = [for r in aws_ecr_repository.repo : r.arn]
  }
  statement {
    actions   = ["s3:GetObject", "s3:GetObjectVersion"]
    resources = ["${aws_s3_bucket.artifacts.arn}/source/*"]
  }
  statement {
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.build.arn}:*"]
  }
}

resource "aws_iam_role_policy" "codebuild" {
  name   = "build"
  role   = aws_iam_role.codebuild.id
  policy = data.aws_iam_policy_document.codebuild.json
}

resource "aws_codebuild_project" "images" {
  name         = "${var.name}-images"
  service_role = aws_iam_role.codebuild.arn
  description  = "Builds the HabitLoop container images from the uploaded source zip and pushes them to ECR"

  source {
    type      = "S3"
    location  = "${aws_s3_bucket.artifacts.id}/source/habitloop-source.zip"
    buildspec = file("${path.module}/../deploy/buildspec.yml")
  }

  artifacts { type = "NO_ARTIFACTS" }

  environment {
    compute_type    = "BUILD_GENERAL1_SMALL"
    image           = "aws/codebuild/standard:7.0"
    type            = "LINUX_CONTAINER"
    privileged_mode = true # required to run the Docker daemon

    environment_variable {
      name  = "ECR_REGISTRY"
      value = "${local.account_id}.dkr.ecr.${var.region}.amazonaws.com"
    }
    environment_variable {
      name  = "IMAGE_TAG"
      value = var.image_tag
    }
    environment_variable {
      name  = "IMAGES"
      value = join(" ", [for k, v in local.images : "${k}=${v}"])
    }
    environment_variable {
      name  = "PROJECT_NAME"
      value = var.name
    }
  }

  logs_config {
    cloudwatch_logs { group_name = aws_cloudwatch_log_group.build.name }
  }

  build_timeout = 30
}
