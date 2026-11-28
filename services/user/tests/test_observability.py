"""Audit logging and metrics: the right events are recorded and secrets never are."""

from __future__ import annotations

import logging
import secrets

import pytest
from habitloop_common.errors import ProblemError
from habitloop_common.metrics import EmfMetrics, RecordingMetrics
from hl_user.db import Database
from hl_user.schemas import LoginRequest
from hl_user.security import PasswordService, TokenIssuer
from hl_user.service import UserService
from hl_user.settings import UserSettings

pytestmark = pytest.mark.integration
BASE = "/api/user/v1"


def test_audit_events_are_recorded_and_secrets_are_never_logged(api, client, keypair, caplog):
    caplog.set_level(logging.DEBUG)
    admin = api.register_admin()
    token = api.invite(admin)
    member = api.register_member(token)
    client.post(f"{BASE}/auth/login", json={"email": admin.email, "password": "wrong-password-1"})
    client.get(f"{BASE}/tenants/me/invites", headers=member.auth)  # forbidden for a member
    client.get(f"{BASE}/users/me", headers={"Authorization": "Bearer garbage.token.value"})

    events = {getattr(r, "event", None) for r in caplog.records}
    assert {
        "registration.success",
        "login.success",
        "login.failure",
        "invitation.created",
        "invitation.redeemed",
        "auth.denied",
    } <= events

    haystack = "\n".join(
        f"{r.getMessage()} {sorted((k, str(v)) for k, v in r.__dict__.items())}"
        for r in caplog.records
    )
    secrets_that_must_not_appear = [
        api.password,
        "wrong-password-1",
        admin.token,
        member.token,
        token,
        "PRIVATE KEY",
        keypair[0].splitlines()[1],
        admin.email,
        member.email,
        "argon2id",
    ]
    for secret in secrets_that_must_not_appear:
        assert secret not in haystack, f"leaked into logs: {secret[:12]}..."


def test_security_metrics_are_emitted(api, client, metrics):
    admin = api.register_admin()
    member = api.register_member(api.invite(admin))
    client.post(f"{BASE}/auth/login", json={"email": admin.email, "password": "wrong-password-1"})
    client.get(f"{BASE}/tenants/me/members", headers=member.auth)  # insufficient role
    client.get(f"{BASE}/users/me")  # no credentials
    dup = api.payload({"mode": "create", "name": "Metrics Dup"}, email=admin.email)
    client.post(f"{BASE}/auth/register", json=dup)
    names = metrics.names()
    for expected in (
        "RegistrationSuccess",
        "RegistrationFailure",
        "InvitationCreated",
        "InvitationRedeemed",
        "AuthSuccess",
        "AuthFailure",
        "AuthorizationDenied",
    ):
        assert expected in names, expected
    assert ("RegistrationFailure", 1, {"Reason": "email_exists"}) in metrics.events


def test_emf_metric_line_has_the_cloudwatch_embedded_metric_format():
    import io
    import json

    buffer = io.StringIO()
    EmfMetrics("user", stream=buffer).emit("AuthFailure", Reason="bad_password")
    record = json.loads(buffer.getvalue())
    directive = record["_aws"]["CloudWatchMetrics"][0]
    assert directive["Namespace"] == "HabitLoop"
    assert directive["Metrics"] == [{"Name": "AuthFailure", "Unit": "Count"}]
    assert directive["Dimensions"] == [["Service", "Reason"]]
    assert record["AuthFailure"] == 1 and record["Service"] == "user"


def test_database_outage_becomes_a_503_with_dependency_audit_and_metric(keypair, caplog):
    settings = UserSettings(argon2_time_cost=1, argon2_memory_cost_kib=8192, argon2_parallelism=1)
    recorder = RecordingMetrics()
    dead = Database("postgresql+psycopg://nobody:nobody@127.0.0.1:1/none")
    service = UserService(
        dead, PasswordService(settings), TokenIssuer(keypair[0], "i", "a", 60), recorder
    )
    caplog.set_level(logging.INFO)
    with pytest.raises(ProblemError) as exc:
        service.login(
            LoginRequest(email="someone@example.test", password=secrets.token_urlsafe(12))
        )
    assert exc.value.status == 503 and exc.value.code == "DEPENDENCY"
    assert recorder.names() == ["DependencyError"]
    assert any(getattr(r, "event", "") == "dependency.error" for r in caplog.records)
    dead.dispose()
