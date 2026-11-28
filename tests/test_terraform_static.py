"""STATIC checks of the Terraform source. Terraform is not installed here: these prove consistency and a few safety
properties of the text, NOT that the configuration validates, plans or deploys (no `terraform validate` has run)."""

from __future__ import annotations

import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
TF = REPO / "infra" / "terraform"


def _files() -> dict[str, str]:
    return {p.name: p.read_text(encoding="utf-8") for p in sorted(TF.glob("*.tf"))}


def test_every_file_has_balanced_braces_brackets_and_quotes() -> None:
    for name, text in _files().items():
        body = re.sub(r"<<-?(\w+)\n.*?\n\s*\1\n", "", text, flags=re.S)  # heredocs
        body = re.sub(r"#.*", "", body)
        body = re.sub(r'"(?:\\.|[^"\\])*"', '""', body)
        for a, b in ("{}", "[]", "()"):
            assert body.count(a) == body.count(b), f"{name}: unbalanced {a}{b}"


def test_service_ports_and_routes_equal_the_service_registry() -> None:
    from habitloop_common.config import SERVICES

    text = _files()["main.tf"]
    found = {
        m.group(1): int(m.group(2))
        for m in re.finditer(r"^\s{4}(\w+)\s*=\s*\{ port = (\d+)", text, flags=re.M)
    }
    assert found == {slug: spec.port for slug, spec in SERVICES.items()}


def test_account_guard_has_no_default_and_no_account_id_is_hard_coded() -> None:
    files = _files()
    block = re.search(
        r'variable "allowed_account_ids" \{.*?\n\}', files["variables.tf"], flags=re.S
    )
    assert block and not re.search(r"^\s*default\s*=", block.group(0), flags=re.M)
    assert "allowed_account_ids = var.allowed_account_ids" in files["main.tf"]
    for name, text in files.items():
        assert not re.search(r"(?<![\d.])\d{12}(?![\d.])", text), f"{name}: 12-digit id in source"


def test_no_wildcard_iam_actions_and_no_inline_secrets() -> None:
    for name, text in _files().items():
        assert not re.search(r'actions\s*=\s*\[[^\]]*"\*"', text), f"{name}: wildcard action"
        assert not re.search(
            r"(?i)(password|secret_key|access_key)\s*=\s*\"[^$\"][^\"]+\"", text
        ), name


def test_only_the_alb_is_open_to_the_internet_and_only_on_web_ports() -> None:
    text = _files()["security_groups.tf"]
    for block in re.findall(
        r'resource "aws_vpc_security_group_ingress_rule" "(\w+)" \{(.*?)\n\}', text, flags=re.S
    ):
        name, body = block
        if "0.0.0.0/0" in body:
            assert name in {"alb_https", "alb_http"}, f"{name} is open to the internet"
    assert "aws_security_group.alb.id" in text


def test_database_is_private_encrypted_tls_only_and_iam_authenticated() -> None:
    text = _files()["data.tf"]
    assert "publicly_accessible                 = false" in text
    assert "storage_encrypted = true" in text
    assert "iam_database_authentication_enabled = true" in text
    assert '"rds.force_ssl"' in text and 'value = "1"' in text
    assert "manage_master_user_password = true" in text  # no password in source


def test_data_tier_subnets_have_no_internet_route() -> None:
    text = _files()["network.tf"]
    data_rt = re.search(r'resource "aws_route_table" "data" \{.*?\n\}', text, flags=re.S)
    assert data_rt and "route {" not in data_rt.group(0)
    assert not re.search(r'resource "aws_route" "data', text)


def test_alb_listener_uses_modern_tls_and_http_redirects() -> None:
    text = _files()["alb.tf"]
    assert "ELBSecurityPolicy-TLS13-1-2-2021-06" in text
    assert 'status_code = "HTTP_301"' in text


def test_frontend_uses_default_cloudfront_certificate_and_never_caches_dynamic_pages() -> None:
    text = _files()["frontend.tf"]
    assert "cloudfront_default_certificate = true" in text  # no domain is purchased
    assert "Managed-CachingDisabled" in text
    assert "always-amz-auth" in text and "IamAuth" in text


def test_nothing_is_provisioned_without_the_example_variables_file_being_untracked() -> None:
    assert not list(TF.glob("*.tfvars")), "a real tfvars file must never be committed"
    assert (TF / "terraform.tfvars.example").is_file()


def test_every_cloud_workload_sets_the_explicit_runtime_opt_in() -> None:
    files = _files()
    for name in ("ecs.tf", "dbinit.tf", "messaging.tf"):
        assert "HL_ALLOW_AWS_RUNTIME" in files[name], name
