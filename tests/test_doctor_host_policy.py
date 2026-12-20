"""Doctor projections of the normal run's host-inclusion default."""

import argparse
import dataclasses
import json

import pytest

from afriend import adapters, readiness as readiness_module
from afriend.commands import doctor as doctor_module
from afriend.paths import ADAPTER_DIR
from afriend.providerconfig import ProviderPolicy, ProviderSetting


@pytest.mark.parametrize(
    ("provider", "marker"),
    [("codex", "CODEX_SESSION_ID"), ("claude", "CLAUDECODE")],
)
def test_doctor_reports_the_same_host_default_for_every_host(monkeypatch, capsys, provider, marker):
    """Every host is excluded by default, and a host-only machine is still
    usable: report runs use a fresh worker of the host's provider."""
    adapter = adapters.load_adapters(ADAPTER_DIR)[provider]
    monkeypatch.setattr(doctor_module, "load_adapters", lambda _path: {provider: adapter})
    monkeypatch.setattr(
        doctor_module.providerconfig,
        "load",
        lambda *_args: ProviderPolicy({provider: ProviderSetting(enabled=True)}),
    )
    for host_marker in readiness_module.HOST_ENV_MARKERS:
        monkeypatch.delenv(host_marker, raising=False)
    monkeypatch.setenv(marker, "test-session")
    monkeypatch.setattr(doctor_module.execresolve, "safe_which", lambda binary: f"/bin/{binary}")
    monkeypatch.setattr(
        readiness_module,
        "probe_deny_argv",
        lambda *_args: readiness_module.DenyProbeResult(True, "verified test shim"),
    )

    code = doctor_module.cmd_doctor(argparse.Namespace(json=True, gc=False, out=None))
    payload = json.loads(capsys.readouterr().out)

    assert payload["friends"][0]["state"] == "host-excluded"
    assert payload["usable"] == 0
    assert payload["host_only_fallback"] == provider
    assert code == 0


def test_doctor_projects_excluded_uncontrolled_host_without_enforcement(monkeypatch, capsys):
    provider = "opencode"
    # opencode itself now denies through a private configuration; an adapter
    # declared uncontrolled is what this test is about.
    adapter = dataclasses.replace(
        adapters.load_adapters(ADAPTER_DIR)[provider], external_tools="uncontrolled"
    )
    monkeypatch.setattr(doctor_module, "load_adapters", lambda _path: {provider: adapter})
    monkeypatch.setattr(
        doctor_module.providerconfig,
        "load",
        lambda *_args: ProviderPolicy({provider: ProviderSetting(enabled=True)}),
    )
    for host_marker in readiness_module.HOST_ENV_MARKERS:
        monkeypatch.delenv(host_marker, raising=False)
    monkeypatch.setenv("OPENCODE_SERVER_PASSWORD", "test-session")
    monkeypatch.setattr(doctor_module.execresolve, "safe_which", lambda _binary: "/bin/opencode")
    monkeypatch.setattr(
        doctor_module,
        "enforce",
        lambda *_args: pytest.fail("excluded host must not reach authority enforcement"),
    )
    monkeypatch.setattr(
        doctor_module,
        "build_argv",
        lambda *_args: pytest.fail("excluded host must not reach argv construction"),
    )

    code = doctor_module.cmd_doctor(argparse.Namespace(json=True, gc=False, out=None))
    payload = json.loads(capsys.readouterr().out)

    assert code == 3
    assert payload["usable"] == 0
    # An uncontrolled provider cannot deny external tools, so under the
    # default deny-all authority it is not a host-only fallback either.
    assert payload["host_only_fallback"] is None
    assert payload["friends"] == [
        {
            "auth_classifiable": adapter.auth.declared(),
            "effort": adapter.effort_kind,
            "effort_control": adapter.effort_kind,
            "output_schema": "enforced" if adapter.schema_flag else "prompt-only",
            "usage": "reported",
            "external_tools": "uncontrolled",
            "external_tool_grant": None,
            "model": None,
            "name": provider,
            "readonly": False,
            "reason": "excluded because it is the detected host provider; reversible per"
            " run: --include-self adds it as advisory host review, and an explicit"
            " --friend NAME:LENS with --fresh-host-worker makes it an independent"
            " fresh worker",
            "schema": False,
            "state": "host-excluded",
            "status": "host-excluded",
            "where": "/bin/opencode",
        }
    ]
