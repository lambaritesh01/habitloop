# Frontend: the SvelteKit server on a Lambda WEB FUNCTION (doc 06, ADR-036, ADR-037) in one of two reversible modes.
#
#   frontend_mode = "cloudfront" (original, mandatory-by-assignment architecture)
#       CloudFront origin access control (signing behaviour always-amz-auth, unsigned payload for POST) in front of an IamAuth
#       endpoint that only this distribution may invoke; /_app/immutable/* from S3; CloudFront Function forwards the viewer host.
#       BLOCKED on the personal account until AWS Support verifies it for CloudFront (smoke test S1, 403 on CreateDistribution).
#
#   frontend_mode = "direct" (urgent fallback, ADR-037)
#       The AWS-managed regional HTTPS endpoint of the Web Function (`*.lambda-web.<region>.on.aws`, TLS by AWS) is the public
#       URL, with auth type ApplicationManaged: Lambda does not authenticate requests, the SvelteKit application does
#       (HttpOnly session cookie, CSRF origin check, hooks-enforced authorization). The browser's Origin equals the endpoint
#       origin, so SvelteKit needs no ORIGIN or forwarded-host settings. Static assets are served by the same server from the
#       package (adapter-node); the S3 bucket stays private and holds nothing publicly readable. There is NO CDN and NO WAF
#       (the endpoint does not support WAF association): protection is the application plus endpoint throttling
#       (`rate_limit`) and a cap on execution environments (`max_environments`). A regional endpoint is NOT equivalent to a CDN.
#
# Both modes need the code bucket to be versioned with a Lambda read policy (messaging.tf), found by smoke test S1.

locals {
  cloudfront = var.frontend_mode == "cloudfront"
  web_count  = var.deploy_workloads ? 1 : 0
  cf_count   = local.cloudfront && var.deploy_workloads ? 1 : 0
}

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
  count                             = local.cf_count
  name                              = "${var.name}-s3"
  origin_access_control_origin_type = "s3"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}

resource "aws_cloudfront_origin_access_control" "web" {
  count                             = local.cf_count
  name                              = "${var.name}-web-function"
  origin_access_control_origin_type = "lambda"
  signing_behavior                  = "always-amz-auth"
  signing_protocol                  = "sigv4" # regional endpoint (SigV4a is only for global endpoints)
}

# ---- the SvelteKit server --------------------------------------------------------------------------------------------
resource "aws_lambdaweb_function" "ssr" {
  count         = local.web_count
  function_name = "${var.name}-frontend"
}

resource "aws_lambdaweb_function_revision" "ssr" {
  count         = local.web_count
  function_name = aws_lambdaweb_function.ssr[0].function_name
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
    environment_variables = merge(
      {
        HL_BACKEND_CA_PEM             = tls_self_signed_cert.ca.cert_pem
        HL_SERVICE_URL_USER           = local.alb_base
        HL_SERVICE_URL_ACTIVITY       = local.alb_base
        HL_SERVICE_URL_CHALLENGE      = local.alb_base
        HL_SERVICE_URL_INTEGRATION    = local.alb_base
        HL_SERVICE_URL_ANALYTICS      = local.alb_base
        HL_SERVICE_URL_RECOMMENDATION = local.alb_base
      },
      # behind CloudFront the origin is the viewer's host, forwarded by a CloudFront Function
      local.cloudfront ? { HOST_HEADER = "x-forwarded-host", PROTOCOL_HEADER = "cloudfront-forwarded-proto" } : {}
    )
  }
}

resource "aws_lambdaweb_function_endpoint" "ssr" {
  count         = local.web_count
  function_name = aws_lambdaweb_function.ssr[0].function_name
  endpoint_name = "main"
  endpoint_type = "HomeRegion"
  auth_type     = local.cloudfront ? "IamAuth" : "ApplicationManaged"

  revision_weight {
    revision_id = aws_lambdaweb_function_revision.ssr[0].revision_id
    weight      = 100
  }

  # Abuse protection of the public endpoint (direct mode): a request-rate ceiling and a cap on execution environments.
  dynamic "throttle_config" {
    for_each = local.cloudfront ? [] : [1]
    content {
      rate_limit = var.web_rate_limit
    }
  }
  dynamic "scaling_config" {
    for_each = local.cloudfront ? [] : [1]
    content {
      max_environments = var.web_max_environments
    }
  }
}

# CloudFront mode: only this distribution may invoke the endpoint.
data "aws_iam_policy_document" "web_endpoint" {
  count = local.cf_count
  statement {
    actions   = ["lambda:InvokeWebFunctionEndpoint"]
    resources = [aws_lambdaweb_function_endpoint.ssr[0].arn]
    principals {
      type        = "Service"
      identifiers = ["cloudfront.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "AWS:SourceArn"
      values   = [aws_cloudfront_distribution.main[0].arn]
    }
  }
}

resource "aws_lambdaweb_resource_policy" "ssr" {
  count        = local.cf_count
  resource_arn = aws_lambdaweb_function_endpoint.ssr[0].arn
  policy       = data.aws_iam_policy_document.web_endpoint[0].json
}

# ---- CloudFront mode only --------------------------------------------------------------------------------------------
resource "aws_cloudfront_function" "forwarded_host" {
  count   = local.cf_count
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

data "aws_cloudfront_cache_policy" "disabled" {
  count = local.cf_count
  name  = "Managed-CachingDisabled"
}

data "aws_cloudfront_cache_policy" "optimized" {
  count = local.cf_count
  name  = "Managed-CachingOptimized"
}

# The viewer Host header is deliberately NOT forwarded (the Web Function endpoint answers 404 for the distribution's name).
# x-forwarded-proto is not allowed in an origin request policy; CloudFront-Forwarded-Proto is (smoke test S1).
resource "aws_cloudfront_origin_request_policy" "ssr" {
  count = local.cf_count
  name  = "${var.name}-ssr"
  cookies_config { cookie_behavior = "all" }
  query_strings_config { query_string_behavior = "all" }
  headers_config {
    header_behavior = "whitelist"
    headers { items = ["Origin", "Accept", "Content-Type", "x-forwarded-host", "CloudFront-Forwarded-Proto"] }
  }
}

resource "aws_cloudfront_distribution" "main" {
  count           = local.cf_count
  enabled         = true
  is_ipv6_enabled = true
  http_version    = "http2and3"
  price_class     = "PriceClass_100"
  comment         = "${var.name} frontend"

  origin {
    origin_id                = "s3-static"
    domain_name              = aws_s3_bucket.frontend.bucket_regional_domain_name
    origin_access_control_id = aws_cloudfront_origin_access_control.s3[0].id
  }

  origin {
    origin_id                = "web-function"
    domain_name              = aws_lambdaweb_function_endpoint.ssr[0].domain_name
    origin_access_control_id = aws_cloudfront_origin_access_control.web[0].id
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
    cache_policy_id        = data.aws_cloudfront_cache_policy.optimized[0].id
    compress               = true
  }

  # Everything else (pages, form actions, the BFF endpoints) is dynamic: never cached, all methods allowed.
  default_cache_behavior {
    target_origin_id         = "web-function"
    viewer_protocol_policy   = "redirect-to-https"
    allowed_methods          = ["GET", "HEAD", "OPTIONS", "PUT", "POST", "PATCH", "DELETE"]
    cached_methods           = ["GET", "HEAD"]
    cache_policy_id          = data.aws_cloudfront_cache_policy.disabled[0].id
    origin_request_policy_id = aws_cloudfront_origin_request_policy.ssr[0].id
    compress                 = true

    function_association {
      event_type   = "viewer-request"
      function_arn = aws_cloudfront_function.forwarded_host[0].arn
    }
  }

  restrictions {
    geo_restriction { restriction_type = "none" }
  }

  viewer_certificate { cloudfront_default_certificate = true }
}

data "aws_iam_policy_document" "frontend_bucket" {
  count = local.cf_count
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
      values   = [aws_cloudfront_distribution.main[0].arn]
    }
  }
}

resource "aws_s3_bucket_policy" "frontend" {
  count  = local.cf_count
  bucket = aws_s3_bucket.frontend.id
  policy = data.aws_iam_policy_document.frontend_bucket[0].json
}
