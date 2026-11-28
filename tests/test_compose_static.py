"""STATIC checks of the Docker/Compose files. These do NOT prove the stack runs.

Docker builds and `docker compose up` have not been executed (no container runtime in Phase 2).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, cast

import yaml

REPO = Path(__file__).resolve().parents[1]
COMPOSE = REPO / "local" / "compose" / "docker-compose.yml"
SLUGS = ["user", "activity", "challenge", "integration", "analytics", "recommendation"]


def _compose() -> dict[str, Any]:
    return cast(dict[str, Any], yaml.safe_load(COMPOSE.read_text(encoding="utf-8")))


def test_compose_parses_and_declares_expected_services() -> None:
    services = _compose()["services"]
    assert {"postgres", "moto", "migrate", "frontend", "gateway", *SLUGS} <= set(services)


def test_depends_on_targets_exist() -> None:
    services = _compose()["services"]
    for name, spec in services.items():
        deps = spec.get("depends_on", {})
        for dep in deps if isinstance(deps, list) else deps.keys():
            assert dep in services, f"{name} depends on unknown service {dep}"


def test_build_contexts_and_dockerfiles_exist() -> None:
    for name, spec in _compose()["services"].items():
        build = spec.get("build")
        if not build:
            continue
        context = (COMPOSE.parent / build["context"]).resolve()
        dockerfile = context / build.get("dockerfile", "Dockerfile")
        assert dockerfile.is_file(), f"{name}: missing {dockerfile}"


def test_every_service_has_a_dockerfile_with_matching_port_and_user() -> None:
    from habitloop_common.config import SERVICES

    for slug, spec in SERVICES.items():
        text = (REPO / "services" / slug / "Dockerfile").read_text(encoding="utf-8")
        assert f"EXPOSE {spec.port}" in text
        assert f"hl_{slug}.main:create_app" in text
        assert "USER 10001" in text, f"{slug} must not run as root"


def test_published_ports_bind_to_loopback_only() -> None:
    for name, spec in _compose()["services"].items():
        for port in spec.get("ports", []):
            assert str(port).startswith("127.0.0.1:"), f"{name} publishes {port} beyond loopback"


def test_stateful_and_long_running_services_have_healthchecks() -> None:
    services = _compose()["services"]
    for name in ("postgres", "moto", "gateway"):
        assert "healthcheck" in services[name], name


def test_no_inline_secrets_or_personal_paths() -> None:
    text = COMPOSE.read_text(encoding="utf-8")
    for match in re.finditer(r"(?i)(password|secret|token)\w*\s*:\s*(\S+)", text):
        value = match.group(2)
        allowed = value.startswith("${") or value in {"local", "{}"}
        assert allowed, f"literal secret-like: {match.group(0)}"
    for banned in ("OneDrive", Path.home().name, "C:\\", "/Users/"):
        assert banned.lower() not in text.lower(), f"banned token {banned!r} in compose file"


def test_service_urls_in_frontend_match_registry_ports() -> None:
    from habitloop_common.config import SERVICES

    env = _compose()["services"]["frontend"]["environment"]
    for slug, spec in SERVICES.items():
        assert env[f"HL_SERVICE_URL_{slug.upper()}"] == f"http://{slug}:{spec.port}"


# ---- Phase 6A readiness checks (still STATIC: they prove consistency, not that containers run) ----

LOOPS = {
    "integration-relay": "hl_integration.relay",
    "relay": "hl_activity.relay",
    "worker": "hl_challenge.worker",
    "challenge-relay": "hl_challenge.relay",
    "analytics-consumer": "hl_analytics.consumer",
    "scheduler": "hl_activity.maintenance",
}


def _env(name: str) -> dict[str, str]:
    return {k: str(v) for k, v in _compose()["services"][name].get("environment", {}).items()}


def test_every_bootstrap_variable_is_passed_by_the_init_script_and_compose() -> None:
    sql = (REPO / "infra" / "db" / "bootstrap.sql").read_text(encoding="utf-8")
    needed = set(re.findall(r":'(\w+_pw)'", sql))
    assert len(needed) == 11
    script = (REPO / "local" / "compose" / "initdb" / "10-bootstrap.sh").read_text(encoding="utf-8")
    passed = set(re.findall(r"-v (\w+_pw)=", script))
    assert needed == passed, f"bootstrap variables not passed: {needed - passed}"
    pg_env = _env("postgres")
    for var in needed:
        assert f"HL_PW_{var.removesuffix('_pw').upper()}" in pg_env, var


def test_pipeline_loops_and_emulator_init_are_services_with_explicit_intervals() -> None:
    services = _compose()["services"]
    for name, module in LOOPS.items():
        cmd = services[name]["command"]
        assert module in cmd and "--loop" in cmd, name
        assert services[name]["depends_on"]["emulator-init"]["condition"] == (
            "service_completed_successfully"
        )
    assert services["emulator-init"]["command"][-2:] == ["hl_analytics.ops", "init"]
    assert services["analytics"]["depends_on"]["emulator-init"]["condition"] == (
        "service_completed_successfully"
    )


def test_pipeline_roles_are_least_privilege_per_stage() -> None:
    expect = {
        "relay": {"HL_RELAY_DB_URL": "svc_relay"},
        "integration-relay": {
            "HL_RELAY_DB_URL": "svc_relay",
            "HL_INTEGRATION_WORKER_DB_URL": "svc_integration_worker",
        },
        "worker": {"HL_WORKER_DB_URL": "svc_challenge_worker"},
        "challenge-relay": {"HL_RELAY_DB_URL": "svc_relay"},
        "scheduler": {"HL_SCHEDULER_DB_URL": "svc_scheduler"},
    }
    for name, urls in expect.items():
        env = _env(name)
        for var, role in urls.items():
            assert env[var].startswith(f"postgresql+psycopg://{role}:"), (name, var)
    assert "HL_DB_URL" not in _env("scheduler")


def test_challenge_events_file_is_on_a_writable_volume() -> None:
    spec = _compose()["services"]["challenge-relay"]
    path = _env("challenge-relay")["HL_CHALLENGE_EVENTS_FILE"]
    assert any(str(v).split(":")[1] == path.rsplit("/", 1)[0] for v in spec["volumes"])


def test_inter_service_urls_agree_with_the_service_registry() -> None:
    from habitloop_common.config import SERVICES

    expected = {
        "challenge": {"HL_ACTIVITY_URL": "activity", "HL_USER_URL": "user"},
        "integration": {"HL_ACTIVITY_URL": "activity"},
        "recommendation": {"HL_ACTIVITY_URL": "activity", "HL_ANALYTICS_URL": "analytics"},
    }
    for name, urls in expected.items():
        env = _env(name)
        for var, target in urls.items():
            assert env[var] == f"http://{target}:{SERVICES[target].port}", (name, var)


def test_token_verifying_services_receive_only_the_public_key() -> None:
    for slug in ("activity", "challenge", "integration", "analytics", "recommendation"):
        env = _env(slug)
        assert "HL_JWT_PUBLIC_KEY_PEM" in env, slug
        assert "HL_JWT_PRIVATE_KEY_PEM" not in env, slug
    assert "HL_JWT_PRIVATE_KEY_PEM" in _env("user")


def test_emulator_endpoints_are_local_and_no_real_aws_credentials_are_configured() -> None:
    text = COMPOSE.read_text(encoding="utf-8")
    assert "amazonaws.com" not in text
    for name in (*LOOPS, "analytics", "emulator-init"):
        env = _env(name)
        assert env["AWS_ACCESS_KEY_ID"] == "local" and env["AWS_SECRET_ACCESS_KEY"] == "local"
        for var in ("HL_DYNAMODB_ENDPOINT", "HL_SQS_ENDPOINT"):
            if var in env:
                assert env[var].startswith("http://moto:"), (name, var)


def test_frontend_and_gateway_wait_for_healthy_backends() -> None:
    services = _compose()["services"]
    for name in ("frontend", "gateway"):
        deps = services[name]["depends_on"]
        for slug in SLUGS:
            assert deps[slug]["condition"] == "service_healthy", (name, slug)
    for slug in SLUGS:
        text = (REPO / "services" / slug / "Dockerfile").read_text(encoding="utf-8")
        assert "HEALTHCHECK" in text and f"/api/{slug}/health/live" in text


def test_images_are_not_floating_latest() -> None:
    for name, spec in _compose()["services"].items():
        image = spec.get("image")
        if image:
            assert not image.endswith(":latest") and ":" in image, f"{name}: {image}"


def test_frontend_origin_is_loopback_by_default_and_overridable() -> None:
    assert _env("frontend")["ORIGIN"] == "${HL_FRONTEND_ORIGIN:-http://127.0.0.1:3000}"
    nginx = (REPO / "local" / "gateway" / "nginx.conf").read_text(encoding="utf-8")
    for slug in SLUGS:
        from habitloop_common.config import SERVICES

        assert f"/api/{slug}/" in nginx and f"http://{slug}:{SERVICES[slug].port}" in nginx


# ---- GitHub Actions workflow (manual only, least privilege, pinned) ----

WORKFLOWS = REPO / ".github" / "workflows"


def _workflows() -> list[tuple[Path, dict[str, Any]]]:
    return [
        (p, cast(dict[str, Any], yaml.safe_load(p.read_text(encoding="utf-8"))))
        for p in sorted(WORKFLOWS.glob("*.y*ml"))
    ]


def test_workflows_are_manual_only_with_read_only_permissions() -> None:
    found = _workflows()
    assert found, "no workflow drafted"
    for path, wf in found:
        triggers = (
            cast(dict[Any, Any], wf).get(True) or wf["on"]
        )  # YAML 1.1 parses the key `on` as True
        assert set(triggers) == {"workflow_dispatch"}, f"{path.name}: automatic trigger present"
        assert wf["permissions"] == {"contents": "read"}, path.name
        assert "concurrency" in wf, path.name
        for job_name, job in wf["jobs"].items():
            assert 0 < job["timeout-minutes"] <= 45, f"{path.name}:{job_name}"
            assert job["runs-on"] == "ubuntu-24.04", (
                f"{path.name}:{job_name} (standard runner only)"
            )


def test_workflow_actions_are_pinned_to_full_commit_shas_and_nothing_privileged() -> None:
    for path, _ in _workflows():
        raw = path.read_text(encoding="utf-8")
        text = "\n".join(ln for ln in raw.splitlines() if not ln.lstrip().startswith("#"))
        for uses in re.findall(r"uses:\s*(\S+)", text):
            assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", uses), f"{path.name}: {uses}"
        for banned in ("pull_request_target", "self-hosted", "aws-actions", "id-token"):
            assert banned not in text, f"{path.name}: {banned}"
        assert "${{ secrets." not in text, f"{path.name}: repository secrets are not used"
        assert "retention-days" in text


def test_runtime_imports_of_each_package_are_declared_dependencies() -> None:
    """Per-service images install only that service's locked dependencies (a missing one crashed every service in CI)."""
    import ast
    import sys
    import tomllib

    alias = {
        "jwt": "pyjwt",
        "yaml": "pyyaml",
        "starlette": "fastapi",
        "botocore": "boto3",
        "argon2": "argon2-cffi",
    }
    packages = [(REPO / "libs" / "habitloop_common", "habitloop_common")] + [
        (REPO / "services" / s, f"hl_{s}") for s in SLUGS
    ]
    declared_common = {
        re.split(r"[\[<>=]", d)[0].lower().replace("_", "-")
        for d in tomllib.loads((packages[0][0] / "pyproject.toml").read_text("utf-8"))["project"][
            "dependencies"
        ]
    }
    for root, module in packages:
        project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        declared = {
            re.split(r"[\[<>=]", d)[0].lower().replace("_", "-") for d in project["dependencies"]
        }
        if module != "habitloop_common":
            declared |= declared_common
        own = {"habitloop_common", module}
        for py in (root / module).rglob("*.py"):
            if py.name == "testing.py":  # test-support helper with dev-only imports
                continue
            for node in ast.walk(ast.parse(py.read_text(encoding="utf-8"))):
                names = (
                    [a.name for a in node.names]
                    if isinstance(node, ast.Import)
                    else [node.module or ""]
                    if isinstance(node, ast.ImportFrom) and node.level == 0
                    else []
                )
                for name in names:
                    top = name.split(".")[0]
                    if not top or top in sys.stdlib_module_names or top in own:
                        continue
                    if top.startswith("hl_") or top == "pytest":
                        continue
                    dep = alias.get(top, top).lower().replace("_", "-")
                    assert dep in declared, f"{py.relative_to(REPO)} imports {top!r}, not declared"
