# Frontend: S3 (static assets) + CloudFront + the SvelteKit server on Lambda behind a Function URL (doc 06, ADR-003).
#
# Decision D3 (form POST security): CloudFront origin access control for a Lambda Function URL requires the CLIENT to send
# a SHA-256 of the request body, which a browser form post cannot do, so the Function URL is NOT IAM-protected. Instead:
#   * CloudFront adds a secret header (x-origin-verify) and the SvelteKit server rejects requests without it
#     (src/lib/server/origin.ts; enabled by HL_ORIGIN_VERIFY);
#   * a CloudFront Function copies the viewer's Host to x-forwarded-host and sets x-forwarded-proto=https, and the server
#     is started with HOST_HEADER / PROTOCOL_HEADER so SvelteKit's CSRF origin check compares the browser's Origin with
#     the CloudFront domain WITHOUT a hard-coded ORIGIN (which would create a Terraform dependency cycle);
#   * dynamic responses are never cached (Cache-Control: no-store from the hooks; the default behaviour uses the managed
#     CachingDisabled policy and forwards all cookies, query strings and the Origin header).
# All of this is UNVERIFIED until gate G0 (a real CloudFront/Function URL round trip with a form post).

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

resource "aws_cloudwatch_log_group" "lambda_frontend" {
  name              = "/aws/lambda/${var.name}-frontend"
  retention_in_days = var.log_retention_days
}

resource "aws_lambda_function" "frontend" {
  function_name = "${var.name}-frontend"
  role          = aws_iam_role.lambda_frontend.arn
  package_type  = "Image"
  image_uri     = var.frontend_image_uri
  memory_size   = 512
  timeout       = 15

  # Writes the pinned CA to /tmp so Node trusts ONLY the project CA for the ALB, then starts the SvelteKit server.
  image_config {
    command = ["sh", "-c", "printf '%s' \"$HL_BACKEND_CA_PEM\" > /tmp/backend-ca.pem && NODE_EXTRA_CA_CERTS=/tmp/backend-ca.pem exec node build"]
  }

  environment {
    variables = {
      PORT                          = "8080"
      AWS_LWA_PORT                  = "8080"
      HOST_HEADER                   = "x-forwarded-host"
      PROTOCOL_HEADER               = "x-forwarded-proto"
      HL_ORIGIN_VERIFY              = random_password.origin_verify.result
      HL_BACKEND_CA_PEM             = tls_self_signed_cert.ca.cert_pem
      HL_SERVICE_URL_USER           = local.alb_base
      HL_SERVICE_URL_ACTIVITY       = local.alb_base
      HL_SERVICE_URL_CHALLENGE      = local.alb_base
      HL_SERVICE_URL_INTEGRATION    = local.alb_base
      HL_SERVICE_URL_ANALYTICS      = local.alb_base
      HL_SERVICE_URL_RECOMMENDATION = local.alb_base
    }
  }

  depends_on = [aws_cloudwatch_log_group.lambda_frontend]
}

resource "aws_lambda_function_url" "frontend" {
  function_name      = aws_lambda_function.frontend.function_name
  authorization_type = "NONE" # protected by the origin-verify header (see above)
}

resource "aws_cloudfront_function" "forwarded_host" {
  name    = "${var.name}-forwarded-host"
  runtime = "cloudfront-js-2.0"
  publish = true
  code    = <<-JS
    function handler(event) {
      var request = event.request;
      request.headers['x-forwarded-host'] = { value: request.headers.host.value };
      request.headers['x-forwarded-proto'] = { value: 'https' };
      return request;
    }
  JS
}

# Managed policies (ids are stable AWS constants).
data "aws_cloudfront_cache_policy" "disabled" { name = "Managed-CachingDisabled" }
data "aws_cloudfront_cache_policy" "optimized" { name = "Managed-CachingOptimized" }

resource "aws_cloudfront_origin_request_policy" "ssr" {
  name = "${var.name}-ssr"
  cookies_config { cookie_behavior = "all" }
  query_strings_config { query_string_behavior = "all" }
  headers_config {
    header_behavior = "whitelist"
    headers { items = ["Origin", "Accept", "Content-Type", "x-forwarded-host", "x-forwarded-proto"] }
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
    origin_id   = "lambda-ssr"
    domain_name = replace(replace(aws_lambda_function_url.frontend.function_url, "https://", ""), "/", "")
    custom_origin_config {
      http_port              = 80
      https_port             = 443
      origin_protocol_policy = "https-only"
      origin_ssl_protocols   = ["TLSv1.2"]
    }
    custom_header {
      name  = "x-origin-verify"
      value = random_password.origin_verify.result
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
    target_origin_id         = "lambda-ssr"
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
