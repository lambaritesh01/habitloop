# Frontend: S3 (static assets) + CloudFront + the SvelteKit server on a Lambda WEB FUNCTION (doc 06, ADR-003, ADR-036).
#
# Gate-G0 decision D3 (revised): AWS now documents Lambda Web Functions (Node.js 24, arm64, zip only, own HTTPS endpoint)
# and CloudFront origin access control for them with the always-amz-auth signing behaviour, under which CloudFront signs
# POST/PUT/PATCH origin requests with an UNSIGNED PAYLOAD, so browser form posts need no body hash. The endpoint uses
# IamAuth and only this distribution may invoke it (resource policy): the origin is not publicly callable, so the earlier
# design (public Function URL plus a shared secret header, kept in git history at commit a264957 as the fallback) is no
# longer needed. Remaining safeguards:
#   * a CloudFront Function copies the viewer Host to x-forwarded-host (the origin request policy excludes the viewer Host,
#     which the endpoint requires; x-forwarded-proto is not allowed in an origin request policy, so CloudFront-Forwarded-Proto
#     is used) and SvelteKit reads HOST_HEADER/PROTOCOL_HEADER, so the CSRF origin check compares the
#     browser's Origin with the CloudFront domain without a hard-coded ORIGIN (which would create a dependency cycle);
#   * dynamic responses are never cached (managed CachingDisabled policy; the hooks send Cache-Control: no-store).
# Verified: the documentation statements and the Terraform provider schema. NOT verified: Free-plan eligibility, pricing
# (the per-unit rates were not retrieved verbatim), a real form POST round trip (smoke test S1 in docs/AWS_DEPLOYMENT.md).

resource "aws_s3_bucket" "frontend" {
  bucket_prefix = "${var.name}-frontend-"
  force_destroy = true
}

resource "aws_s3_bucket_public_access_block" "frontend" {
  bucket                  = aws_s3_bucket.frontend.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_cloudfront_origin_access_control" "s3" {
  name                              = "${var.name}-s3"
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

resource "aws_cloudfront_origin_access_control" "web" {
  name                              = "${var.name}-web-function"
  origin_access_control_origin_type = "lambda"
  signing_behavior                  = "always-amz-auth"
  signing_protocol                  = "sigv4" # regional endpoint (SigV4a is only for global endpoints)
}

# ---- the SvelteKit server --------------------------------------------------------------------------------------------
resource "aws_lambdaweb_function" "ssr" {
  function_name = "${var.name}-frontend"
}

resource "aws_lambdaweb_function_revision" "ssr" {
  function_name = aws_lambdaweb_function.ssr.function_name
  description   = "SvelteKit adapter-node server (package ${var.frontend_package_key})"
  depends_on    = [aws_s3_bucket_policy.artifacts, aws_s3_bucket_versioning.artifacts]

  build_config {
    code_config {
      s3_object {
        bucket = aws_s3_bucket.artifacts.id
        key    = var.frontend_package_key
      }
    }
    runtime_config {
      runtime = "nodejs24.x"
    }
  }

  service_config {
    execution_role_arn = aws_iam_role.lambda_frontend.arn
    timeout_seconds    = 30
    # AWS_LAMBDA_HTTP_ENDPOINT, AWS_REGION and credentials are provided by Lambda and cannot be set here.
    environment_variables = {
      HOST_HEADER                   = "x-forwarded-host"
      PROTOCOL_HEADER               = "cloudfront-forwarded-proto"
      HL_BACKEND_CA_PEM             = tls_self_signed_cert.ca.cert_pem
      HL_SERVICE_URL_USER           = local.alb_base
      HL_SERVICE_URL_ACTIVITY       = local.alb_base
      HL_SERVICE_URL_CHALLENGE      = local.alb_base
      HL_SERVICE_URL_INTEGRATION    = local.alb_base
      HL_SERVICE_URL_ANALYTICS      = local.alb_base
      HL_SERVICE_URL_RECOMMENDATION = local.alb_base
    }
  }
}

resource "aws_lambdaweb_function_endpoint" "ssr" {
  function_name = aws_lambdaweb_function.ssr.function_name
  endpoint_name = "main"
  endpoint_type = "HomeRegion"
  auth_type     = "IamAuth"

  revision_weight {
    revision_id = aws_lambdaweb_function_revision.ssr.revision_id
    weight      = 100
  }
}

# Only this CloudFront distribution may invoke the endpoint.
data "aws_iam_policy_document" "web_endpoint" {
  statement {
    actions   = ["lambda:InvokeWebFunctionEndpoint"]
    resources = [aws_lambdaweb_function_endpoint.ssr.arn]
    principals {
      type        = "Service"
      identifiers = ["cloudfront.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "AWS:SourceArn"
      values   = [aws_cloudfront_distribution.main.arn]
    }
  }
}

resource "aws_lambdaweb_resource_policy" "ssr" {
  resource_arn = aws_lambdaweb_function_endpoint.ssr.arn
  policy       = data.aws_iam_policy_document.web_endpoint.json
}

# ---- CloudFront --------------------------------------------------------------------------------------------------------
resource "aws_cloudfront_function" "forwarded_host" {
  name    = "${var.name}-forwarded-host"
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
data "aws_cloudfront_cache_policy" "optimized" { name = "Managed-CachingOptimized" }

# The viewer Host header is deliberately NOT forwarded (the Web Function endpoint answers 404 for the distribution's name).
resource "aws_cloudfront_origin_request_policy" "ssr" {
  name = "${var.name}-ssr"
  cookies_config { cookie_behavior = "all" }
  query_strings_config { query_string_behavior = "all" }
  headers_config {
    header_behavior = "whitelist"
    headers { items = ["Origin", "Accept", "Content-Type", "x-forwarded-host", "CloudFront-Forwarded-Proto"] }
  }
}

resource "aws_cloudfront_distribution" "main" {
  enabled         = true
  is_ipv6_enabled = true
  http_version    = "http2and3"
  price_class     = "PriceClass_100"
  comment         = "${var.name} frontend"

  origin {
    origin_id                = "s3-static"
    domain_name              = aws_s3_bucket.frontend.bucket_regional_domain_name
    origin_access_control_id = aws_cloudfront_origin_access_control.s3.id
  }

  origin {
    origin_id                = "web-function"
    domain_name              = aws_lambdaweb_function_endpoint.ssr.domain_name
    origin_access_control_id = aws_cloudfront_origin_access_control.web.id
    custom_origin_config {
      http_port              = 80
      https_port             = 443
      origin_protocol_policy = "https-only"
      origin_ssl_protocols   = ["TLSv1.2"]
    }
  }

  # Fingerprinted build output is immutable and served from S3.
  ordered_cache_behavior {
    path_pattern           = "/_app/immutable/*"
    target_origin_id       = "s3-static"
    viewer_protocol_policy = "redirect-to-https"
    allowed_methods        = ["GET", "HEAD"]
    cached_methods         = ["GET", "HEAD"]
    cache_policy_id        = data.aws_cloudfront_cache_policy.optimized.id
    compress               = true
  }

  # Everything else (pages, form actions, the BFF endpoints) is dynamic: never cached, all methods allowed.
  default_cache_behavior {
    target_origin_id         = "web-function"
    viewer_protocol_policy   = "redirect-to-https"
    allowed_methods          = ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"]
    cached_methods           = ["GET", "HEAD"]
    cache_policy_id          = data.aws_cloudfront_cache_policy.disabled.id
    origin_request_policy_id = aws_cloudfront_origin_request_policy.ssr.id
    compress                 = true

    function_association {
      event_type   = "viewer-request"
      function_arn = aws_cloudfront_function.forwarded_host.arn
    }
  }

  restrictions {
    geo_restriction { restriction_type = "none" }
  }

  viewer_certificate { cloudfront_default_certificate = true }
}

data "aws_iam_policy_document" "frontend_bucket" {
  statement {
    actions   = ["s3:GetObject"]
    resources = ["${aws_s3_bucket.frontend.arn}/*"]
    principals {
      type        = "Service"
      identifiers = ["cloudfront.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "AWS:SourceArn"
      values   = [aws_cloudfront_distribution.main.arn]
    }
  }
}

resource "aws_s3_bucket_policy" "frontend" {
  bucket = aws_s3_bucket.frontend.id
  policy = data.aws_iam_policy_document.frontend_bucket.json
}
