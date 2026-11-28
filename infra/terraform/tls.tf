# Trusted TLS without buying a domain (decision D4).
#
# Browser -> CloudFront uses the default *.cloudfront.net certificate (publicly trusted). The SvelteKit Lambda calls the
# public ALB over HTTPS and PINS a project-private CA (NODE_EXTRA_CA_CERTS) instead of trusting the public roots; the
# ALB serves a leaf certificate signed by that CA, imported into ACM (free). The leaf carries a wildcard SAN for the
# regional ELB DNS suffix, so the ALB's generated DNS name validates without knowing it in advance (no dependency cycle).
# Trade-off: the CA private key is in the Terraform state (local, outside the repo). Unverified until gate G0.

resource "tls_private_key" "ca" {
  algorithm   = "ECDSA"
  ecdsa_curve = "P256"
}

resource "tls_self_signed_cert" "ca" {
  private_key_pem       = tls_private_key.ca.private_key_pem
  is_ca_certificate     = true
  validity_period_hours = 24 * 30
  allowed_uses          = ["cert_signing", "crl_signing"]

  subject {
    common_name  = "HabitLoop demo private CA"
    organization = "HabitLoop NAGP case study"
  }
}

resource "tls_private_key" "alb" {
  algorithm   = "ECDSA"
  ecdsa_curve = "P256"
}

resource "tls_cert_request" "alb" {
  private_key_pem = tls_private_key.alb.private_key_pem
  dns_names       = ["*.${var.region}.elb.amazonaws.com", "api.habitloop.internal"]

  subject {
    common_name = "api.habitloop.internal"
  }
}

resource "tls_locally_signed_cert" "alb" {
  cert_request_pem      = tls_cert_request.alb.cert_request_pem
  ca_private_key_pem    = tls_private_key.ca.private_key_pem
  ca_cert_pem           = tls_self_signed_cert.ca.cert_pem
  validity_period_hours = 24 * 30
  allowed_uses          = ["digital_signature", "key_encipherment", "server_auth"]
}

resource "aws_acm_certificate" "alb" {
  private_key       = tls_private_key.alb.private_key_pem
  certificate_body  = tls_locally_signed_cert.alb.cert_pem
  certificate_chain = tls_self_signed_cert.ca.cert_pem

  lifecycle { create_before_destroy = true }
}
