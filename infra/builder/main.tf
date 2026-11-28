# TEMPORARY image builder (decision D6c): CodeBuild is unusable on the new personal account (0 concurrent builds), no
# container runtime exists locally and CI is exhausted, so a Free-plan-eligible EC2 instance builds the images from the source
# zip in S3, pushes them to the private ECR repositories and terminates itself. Destroy this configuration afterwards.
# STATE and variables live outside the repository.
terraform {
  required_version = ">= 1.9"
  required_providers {
    aws = { source = "hashicorp/aws", version = ">= 5.60, < 7.0" }
  }
}

variable "allowed_account_ids" { type = list(string) }
variable "bucket" { type = string }
variable "image_tag" { type = string }
variable "instance_type" {
  type    = string
  default = "t3.small"
}
variable "images" {
  type = map(string)
  default = {
    user           = "services/user/Dockerfile"
    activity       = "services/activity/Dockerfile"
    challenge      = "services/challenge/Dockerfile"
    integration    = "services/integration/Dockerfile"
    analytics      = "services/analytics/Dockerfile"
    recommendation = "services/recommendation/Dockerfile"
    pipeline       = "local/compose/pipeline.Dockerfile"
  }
}

provider "aws" {
  region              = "us-east-1"
  allowed_account_ids = var.allowed_account_ids
  default_tags {
    tags = { Project = "habitloop", ManagedBy = "terraform", Purpose = "image-builder", Temporary = "true" }
  }
}

data "aws_caller_identity" "me" {}
data "aws_vpc" "default" { default = true }
data "aws_ssm_parameter" "ami" { name = "/aws/service/ami-amazon-linux-latest/al2023-ami-kernel-default-x86_64" }

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["ec2.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "builder" {
  name               = "habitloop-image-builder"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

data "aws_iam_policy_document" "builder" {
  statement {
    actions   = ["ecr:GetAuthorizationToken"]
    resources = ["*"]
  }
  statement {
    actions = [
      "ecr:BatchCheckLayerAvailability", "ecr:BatchGetImage", "ecr:CompleteLayerUpload", "ecr:GetDownloadUrlForLayer",
      "ecr:InitiateLayerUpload", "ecr:PutImage", "ecr:UploadLayerPart",
    ]
    resources = ["arn:aws:ecr:us-east-1:${data.aws_caller_identity.me.account_id}:repository/habitloop/*"]
  }
  statement {
    actions   = ["s3:GetObject"]
    resources = ["arn:aws:s3:::${var.bucket}/source/*"]
  }
  statement {
    actions   = ["s3:PutObject"]
    resources = ["arn:aws:s3:::${var.bucket}/build/*"]
  }
}

resource "aws_iam_role_policy" "builder" {
  name   = "builder"
  role   = aws_iam_role.builder.id
  policy = data.aws_iam_policy_document.builder.json
}

resource "aws_iam_instance_profile" "builder" {
  name = "habitloop-image-builder"
  role = aws_iam_role.builder.name
}

# No inbound rule at all: the instance is only reachable by nobody; it only makes outbound calls.
resource "aws_security_group" "builder" {
  name_prefix = "habitloop-builder-"
  description = "Temporary image builder: no inbound"
  vpc_id      = data.aws_vpc.default.id
  egress {
    from_port   = 0
    to_port     = 0
    protocol    = "-1"
    cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "aws_instance" "builder" {
  ami                                  = data.aws_ssm_parameter.ami.value
  instance_type                        = var.instance_type
  iam_instance_profile                 = aws_iam_instance_profile.builder.name
  vpc_security_group_ids               = [aws_security_group.builder.id]
  associate_public_ip_address          = true
  instance_initiated_shutdown_behavior = "terminate"

  metadata_options {
    http_tokens   = "required"
    http_endpoint = "enabled"
  }
  root_block_device {
    volume_size = 30
    volume_type = "gp3"
    encrypted   = true
  }
  user_data = templatefile("${path.module}/userdata.sh", {
    bucket    = var.bucket
    region    = "us-east-1"
    registry  = "${data.aws_caller_identity.me.account_id}.dkr.ecr.us-east-1.amazonaws.com"
    image_tag = var.image_tag
    project   = "habitloop"
    images    = join(" ", [for k, v in var.images : "${k}=${v}"])
  })
  user_data_replace_on_change = true
  tags                        = { Name = "habitloop-image-builder" }
}

output "instance_id" { value = aws_instance.builder.id }
