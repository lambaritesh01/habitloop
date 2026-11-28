# Smoke test S1 (temporary): Lambda Web Function + CloudFront origin access control + a genuine form POST.
# Creates an S3 bucket, a Web Function (echo server), its IamAuth endpoint, an OAC (always-amz-auth), a CloudFront Function
# and a distribution. Destroyed right after the test (`terraform destroy`). State and variables live outside the repository.
terraform {
  required_version = ">= 1.9"
  required_providers {
    aws = { source = "hashicorp/aws", version = ">= 5.60, < 7.0" }
  }
}

variable "allowed_account_ids" { type = list(string) }

provider "aws" {
  region              = "us-east-1"
  allowed_account_ids = var.allowed_account_ids
  default_tags {
    tags = { Project = "habitloop", ManagedBy = "terraform", Purpose = "smoke-s1", Temporary = "true" }
  }
}

resource "aws_s3_bucket" "pkg" {
  bucket_prefix = "habitloop-smoke-s1-"
  force_destroy = true
}

# Lambda Web Functions read their code from a VERSIONED bucket (found by this smoke test).
resource "aws_s3_bucket_versioning" "pkg" {
  bucket = aws_s3_bucket.pkg.id
  versioning_configuration { status = "Enabled" }
}

resource "aws_s3_object" "pkg" {
  depends_on = [aws_s3_bucket_versioning.pkg]
  bucket     = aws_s3_bucket.pkg.id
  key        = "s1.zip"
  source     = "${path.module}/s1.zip"
  etag       = filemd5("${path.module}/s1.zip")
}

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

resource "aws_iam_role" "fn" {
  name               = "habitloop-smoke-s1"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

resource "aws_iam_role_policy_attachment" "logs" {
  role       = aws_iam_role.fn.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSLambdaBasicExecutionRole"
}

resource "aws_lambdaweb_function" "s1" {
  function_name = "habitloop-smoke-s1"
}

resource "aws_lambdaweb_function_revision" "s1" {
  function_name = aws_lambdaweb_function.s1.function_name
  build_config {
    code_config {
      s3_object {
        bucket     = aws_s3_bucket.pkg.id
        key        = aws_s3_object.pkg.key
        version_id = aws_s3_object.pkg.version_id
      }
    }
    runtime_config { runtime = "nodejs24.x" }
  }
  service_config {
    execution_role_arn = aws_iam_role.fn.arn
    timeout_seconds    = 10
  }
  depends_on = [aws_iam_role_policy_attachment.logs, aws_s3_bucket_policy.pkg]
}

resource "aws_lambdaweb_function_endpoint" "s1" {
  function_name = aws_lambdaweb_function.s1.function_name
  endpoint_name = "main"
  endpoint_type = "HomeRegion"
  auth_type     = "IamAuth"
  revision_weight {
    revision_id = aws_lambdaweb_function_revision.s1.revision_id
    weight      = 100
  }
}

resource "aws_cloudfront_origin_access_control" "web" {
  name                              = "habitloop-smoke-s1"
  origin_access_control_origin_type = "lambda"
  signing_behavior                  = "always-amz-auth"
  signing_protocol                  = "sigv4"
}

resource "aws_cloudfront_function" "fwd" {
  name    = "habitloop-smoke-s1-fwd"
  runtime = "cloudfront-js-2.0"
  publish = true
  code    = <<-JS
    function handler(event) {
      var request = event.request;
      request.headers['x-forwarded-host'] = { value: request.headers.host.value };
      return request;
    }
  JS
}

data "aws_cloudfront_cache_policy" "disabled" { name = "Managed-CachingDisabled" }

resource "aws_cloudfront_origin_request_policy" "ssr" {
  name = "habitloop-smoke-s1"
  cookies_config { cookie_behavior = "all" }
  query_strings_config { query_string_behavior = "all" }
  headers_config {
    header_behavior = "whitelist"
    headers { items = ["Origin", "Accept", "Content-Type", "x-forwarded-host", "CloudFront-Forwarded-Proto"] }
  }
}

resource "aws_cloudfront_distribution" "s1" {
  enabled     = true
  price_class = "PriceClass_100"
  comment     = "habitloop smoke s1 (temporary)"
  origin {
    origin_id                = "web"
    domain_name              = aws_lambdaweb_function_endpoint.s1.domain_name
    origin_access_control_id = aws_cloudfront_origin_access_control.web.id
    custom_origin_config {
      http_port              = 80
      https_port             = 443
      origin_protocol_policy = "https-only"
      origin_ssl_protocols   = ["TLSv1.2"]
    }
  }
  default_cache_behavior {
    target_origin_id         = "web"
    viewer_protocol_policy   = "redirect-to-https"
    allowed_methods          = ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"]
    cached_methods           = ["GET", "HEAD"]
    cache_policy_id          = data.aws_cloudfront_cache_policy.disabled.id
    origin_request_policy_id = aws_cloudfront_origin_request_policy.ssr.id
    function_association {
      event_type   = "viewer-request"
      function_arn = aws_cloudfront_function.fwd.arn
    }
  }
  restrictions {
    geo_restriction { restriction_type = "none" }
  }
  viewer_certificate { cloudfront_default_certificate = true }
}

data "aws_iam_policy_document" "endpoint" {
  statement {
    actions   = ["lambda:InvokeWebFunctionEndpoint"]
    resources = [aws_lambdaweb_function_endpoint.s1.arn]
    principals {
      type        = "Service"
      identifiers = ["cloudfront.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "AWS:SourceArn"
      values   = [aws_cloudfront_distribution.s1.arn]
    }
  }
}

resource "aws_lambdaweb_resource_policy" "s1" {
  resource_arn = aws_lambdaweb_function_endpoint.s1.arn
  policy       = data.aws_iam_policy_document.endpoint.json
}

output "url" { value = "https://${aws_cloudfront_distribution.s1.domain_name}" }
output "endpoint_domain" { value = aws_lambdaweb_function_endpoint.s1.domain_name }

# The Lambda service principal must be allowed to read the code object (found by this smoke test).
data "aws_caller_identity" "me" {}

data "aws_iam_policy_document" "pkg" {
  statement {
    actions   = ["s3:GetObject", "s3:GetObjectVersion"]
    resources = ["${aws_s3_bucket.pkg.arn}/*"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [data.aws_caller_identity.me.account_id]
    }
  }
}

resource "aws_s3_bucket_policy" "pkg" {
  bucket = aws_s3_bucket.pkg.id
  policy = data.aws_iam_policy_document.pkg.json
}
