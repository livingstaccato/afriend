"""The omp (`oh-my-pi`) adapter: dispatch wiring, envelope, models JSON,
auth markers, and OmpRuntime against the REAL declared TOML and real omp
v19.8.2 captures.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from afriend import (
    adapters,
    authority,
    cli_homes,
    execresolve,
    failures,
    modeldisplay,
    models,
    normalize,
    providerruntime,
    readiness,
)
from afriend.claimschema import CLAIM_CONTRACT
from afriend.envelopes import envelope_error, unwrap_envelope
from afriend.paths import ADAPTER_DIR
from afriend.spawn import SpawnResult

FIXTURES = Path(__file__).with_name("fixtures")


@pytest.fixture
def registry():
    return adapters.load_adapters(ADAPTER_DIR)


def _spec(**over):
    base = dict(
        name="omp-security-0",
        cli="omp",
        lens="security",
        model="verda/glm-5-4",
        effort="high",
        scope="repo",
        timeout=60,
    )
    base.update(over)
    return adapters.FriendSpec(**base)


def _build(registry, tmp_path, **over):
    adapter = registry["omp"]
    prompt = tmp_path / "p.prompt"
    schema = tmp_path / "s.json"
    prompt.write_text("CHALLENGE THIS ARTIFACT", encoding="utf-8")
    schema.write_text("{}", encoding="utf-8")
    argv, stdin, capability = adapters.build_argv(
        adapter,
        _spec(**over),
        prompt,
        schema,
        authority.DENY_ALL.for_provider("omp"),
    )
    return adapter, argv, stdin, capability


def test_omp_takes_its_prompt_on_stdin(registry, tmp_path):
    """stdin avoids Linux's ~128KB single-argument argv cap."""
    _adapter, argv, stdin, _cap = _build(registry, tmp_path)
    assert stdin == "CHALLENGE THIS ARTIFACT"
    assert "CHALLENGE THIS ARTIFACT" not in argv


def test_omp_argv_holds_the_measured_flag_set(registry, tmp_path):
    _adapter, argv, _stdin, capability = _build(registry, tmp_path)

    for flag in (
        "--print",
        "--mode",
        "json",
        "--no-session",
        "--tools",
        "read,grep,glob",
        "--output-schema",
        str(tmp_path / "s.json"),
        "--model",
        "verda/glm-5-4",
        "--thinking",
        "high",
        "--max-time",
        "60s",
        "--no-tools",
        "--no-extensions",
        "--no-skills",
        "--no-rules",
        "--no-context-files",
        "--no-lsp",
        "--no-pty",
    ):
        assert flag in argv, f"missing {flag!r} in {argv}"
    # --output-schema-mode strict is default and exits 2 without --output-schema.
    assert "--output-schema-mode" not in argv
    assert capability.schema is True
    assert capability.readonly is True
    assert capability.effort == "native"
    assert capability.external_tools == "denied"


def test_omp_doc_scope_keeps_identical_flags(registry, tmp_path):
    _, argv_repo, _, _ = _build(registry, tmp_path, scope="repo")
    _, argv_doc, _, _ = _build(registry, tmp_path, scope="doc")
    assert argv_repo == argv_doc


def test_omp_declares_the_confinement_it_measured(registry):
    """--tools holds for writes but not reads (/etc/hostname), so OS
    confinement is mandatory and ~/.omp/agent is never mounted directly."""
    adapter = registry["omp"]
    assert adapter.is_readonly is True
    assert adapter.is_self_confining is False
    assert adapter.needs_os_confinement is True
    assert adapter.sandbox_confine is True
    assert adapter.sandbox_readonly_workdir is True
    assert adapter.sandbox_read == ()
    assert adapter.sandbox_write == ()


def test_omp_deny_probe_is_a_capability_probe(registry):
    adapter = registry["omp"]
    assert adapter.external_tools == "deny-argv"
    assert adapter.deny_external_tools_probe_argv[-1] == "--help"
    assert set(adapter.deny_external_tools_argv) < set(adapter.deny_external_tools_probe_argv)
    assert set(adapter.deny_external_tools_probe_markers) <= set(adapter.deny_external_tools_argv)


def test_omp_env_pass_has_no_inline_api_keys(registry):
    adapter = registry["omp"]
    assert not any(
        name.endswith("_API_KEY") or name.endswith("_TOKEN") for name in adapter.env_pass
    )
    assert {"HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "PI_CODING_AGENT_DIR"} <= set(adapter.env_pass)


def test_omp_display_name_and_host_marker():
    assert modeldisplay.PROVIDER_DISPLAY_NAMES["omp"] == "oh-my-pi"
    assert readiness.detect_host({"OMPCODE": "1"}) == "omp"


def test_omp_declares_json_model_listing(registry):
    adapter = registry["omp"]
    assert list(adapter.models_argv) == ["models", "--no-extensions", "--json"]
    assert adapter.models_format == "json"


def test_models_json_format_parses_selectors_and_provider_id_fallback(
    monkeypatch, registry, tmp_path
):
    monkeypatch.setattr(execresolve, "safe_which", lambda name: str(tmp_path / "bin" / name))
    payload = {
        "models": [
            {
                "provider": "gemini-vertex",
                "id": "gemini-4-neon",
                "selector": "gemini-vertex/gemini-4-neon",
            },
            {"provider": "verda", "id": "glm-5-4"},
            {
                "provider": "gemini-vertex",
                "id": "gemini-4-neon",
                "selector": "gemini-vertex/gemini-4-neon",
            },
            {"provider": "bad", "id": "has space"},
            {"provider": "missing-id"},
            "not-a-dict",
        ]
    }
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(
            args=["omp"], returncode=0, stdout=json.dumps(payload), stderr=""
        ),
    )
    result = models.list_models(registry["omp"])
    assert result.supported is True
    assert result.error is None
    assert result.models == ("gemini-vertex/gemini-4-neon", "verda/glm-5-4")


def test_models_json_format_rejects_invalid_json(monkeypatch, registry, tmp_path):
    monkeypatch.setattr(execresolve, "safe_which", lambda name: str(tmp_path / "bin" / name))
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **k: subprocess.CompletedProcess(
            args=["omp"], returncode=0, stdout="not json at all", stderr=""
        ),
    )
    result = models.list_models(registry["omp"])
    assert result.error is not None and "no recognizable" in result.error


def test_omp_yield_findings_fixture_normalizes(registry):
    adapter = registry["omp"]
    raw = (FIXTURES / "omp_yield_findings.ndjson").read_text(encoding="utf-8")
    res = normalize.normalize(
        raw,
        contract=CLAIM_CONTRACT,
        structured_output=adapter.structured_output,
        envelope=adapter.envelope,
    )
    assert res.errors == []
    assert res.payload is not None
    assert res.payload["no_findings"] is False
    assert res.payload["findings"][0]["severity"] == "high"
    assert res.payload["findings"][0]["location"] == "auth.py:5"


def test_omp_yield_no_findings_fixture_normalizes(registry):
    adapter = registry["omp"]
    raw = (FIXTURES / "omp_yield_no_findings.ndjson").read_text(encoding="utf-8")
    res = normalize.normalize(
        raw,
        contract=CLAIM_CONTRACT,
        structured_output=adapter.structured_output,
        envelope=adapter.envelope,
    )
    assert res.errors == []
    assert res.payload == {"no_findings": True, "findings": None}


def test_omp_text_fallback_fixture_normalizes(registry):
    adapter = registry["omp"]
    raw = (FIXTURES / "omp_text_findings.ndjson").read_text(encoding="utf-8")
    res = normalize.normalize(
        raw,
        contract=CLAIM_CONTRACT,
        structured_output=adapter.structured_output,
        envelope=adapter.envelope,
    )
    assert res.errors == []
    assert res.payload is not None
    assert res.payload["findings"][0]["claim"] == "missing retry cap"


def test_omp_failed_yield_retry_is_ignored_and_success_yield_wins(registry):
    adapter = registry["omp"]
    stream = "\n".join(
        [
            json.dumps(
                {
                    "type": "tool_execution_end",
                    "toolName": "yield",
                    "result": {
                        "content": [{"type": "text", "text": "Schema validation failed"}],
                        "details": {"data": {"bad": True}, "status": "error"},
                    },
                    "isError": True,
                }
            ),
            json.dumps(
                {
                    "type": "tool_execution_end",
                    "toolName": "yield",
                    "result": {
                        "content": [{"type": "text", "text": "Result submitted."}],
                        "details": {
                            "data": {"no_findings": True, "findings": None},
                            "status": "success",
                        },
                    },
                    "isError": False,
                }
            ),
        ]
    )
    res = normalize.normalize(
        stream,
        contract=CLAIM_CONTRACT,
        structured_output=adapter.structured_output,
        envelope=adapter.envelope,
    )
    assert res.errors == []
    assert res.payload == {"no_findings": True, "findings": None}


def test_omp_auth_error_fixture_extracts_error_and_classifies_auth(registry):
    adapter = registry["omp"]
    assert adapter.envelope is not None
    raw = (FIXTURES / "omp_auth_error.ndjson").read_text(encoding="utf-8")
    assert unwrap_envelope(raw, adapter.envelope) is None
    err = envelope_error(raw, adapter.envelope)
    assert err is not None
    assert '"type":"authentication_error"' in err

    outcome = SpawnResult(
        argv=["omp"],
        exit_code=1,
        stdout=raw,
        stderr="",
        duration_s=0.3,
        timed_out=False,
        result=normalize.NormalizeResult(None, ["no payload"], False),
        failure_reason="exit 1",
        orphans_suspected=False,
        provider_error=err,
    )
    assert failures.classify(outcome, adapter) == failures.AUTH


def test_omp_missing_api_key_stderr_classifies_auth(registry):
    adapter = registry["omp"]
    outcome = SpawnResult(
        argv=["omp"],
        exit_code=1,
        stdout='{"type":"session","version":3}\n',
        stderr="error: No API key found for anthropic.\n",
        duration_s=0.2,
        timed_out=False,
        result=normalize.NormalizeResult(None, ["no payload"], False),
        failure_reason="exit 1",
        orphans_suspected=False,
    )
    assert failures.classify(outcome, adapter) == failures.AUTH


def test_omp_runtime_prepare_seed_and_cleanup(monkeypatch, registry, tmp_path):
    source = tmp_path / "operator" / ".omp" / "agent"
    source.mkdir(parents=True)
    (source / "agent.db").write_bytes(b"sqlite-db")
    (source / "agent.db-wal").write_bytes(b"wal")
    (source / "config.yml").write_text("model: verda/glm-5-4\n", encoding="utf-8")
    (source / "models.yml").write_text("providers: {}\n", encoding="utf-8")
    # Sensitive/unneeded state must NOT be copied into the seeded home.
    (source / "mcp.json").write_text('{"mcpServers":{}}', encoding="utf-8")
    (source / "sessions").mkdir()
    (source / "sessions" / "old.jsonl").write_text("secret\n", encoding="utf-8")

    adc_file = tmp_path / "adc.json"
    adc_file.write_text('{"type":"authorized_user"}', encoding="utf-8")
    adc_dir = tmp_path / "adc-dir"
    adc_dir.mkdir()

    monkeypatch.chdir(tmp_path)
    runtime = providerruntime.runtime_for("omp")
    assert isinstance(runtime, providerruntime.OmpRuntime)

    unconfined = {"PI_CODING_AGENT_DIR": "rel-agent"}
    runtime.prepare_unconfined_env(unconfined, {})
    assert unconfined["PI_CODING_AGENT_DIR"] == str((tmp_path / "rel-agent").resolve())

    private_root = tmp_path / "work.private"
    adapter = registry["omp"]
    setup = runtime.prepare_confined(
        adapter,
        {"GOOGLE_APPLICATION_CREDENTIALS": str(adc_file)},
        tmp_path,
        "/usr/local/bin/omp",
        private_root,
    )
    assert setup.seeded_home == private_root / "omp-agent"
    assert setup.env_overrides == {"PI_CODING_AGENT_DIR": str(private_root / "omp-agent")}
    assert setup.extra_reads == (str(adc_file),)

    # A directory in GOOGLE_APPLICATION_CREDENTIALS must never become a subtree grant.
    setup_dir = runtime.prepare_confined(
        adapter,
        {"GOOGLE_APPLICATION_CREDENTIALS": str(adc_dir)},
        tmp_path,
        "/usr/local/bin/omp",
        private_root,
    )
    assert setup_dir.extra_reads == ()

    runtime.seed_before_launch(setup, {"PI_CODING_AGENT_DIR": str(source)})
    seeded = private_root / "omp-agent"
    assert (seeded / "agent.db").read_bytes() == b"sqlite-db"
    assert (seeded / "agent.db-wal").read_bytes() == b"wal"
    assert (seeded / "config.yml").is_file()
    assert (seeded / "models.yml").is_file()
    assert not (seeded / "mcp.json").exists()
    assert not (seeded / "sessions").exists()

    # Mutating the seeded copy leaves the operator's real dir untouched.
    (seeded / "config.yml").write_text("tampered\n", encoding="utf-8")
    assert (source / "config.yml").read_text(encoding="utf-8") == "model: verda/glm-5-4\n"

    assert runtime.cleanup_after_launch(setup) is None
    assert not private_root.exists()


def test_omp_runtime_cleanup_reports_oserror(monkeypatch, tmp_path):
    private_root = tmp_path / "work.private"
    setup = providerruntime.ConfinedSetup(
        adapter_reads=(),
        seeded_home=private_root / "omp-agent",
    )

    def boom(_path):
        raise OSError("busy")

    monkeypatch.setattr(cli_homes, "remove", boom)
    error = providerruntime.runtime_for("omp").cleanup_after_launch(setup)
    assert error is not None
    assert error.startswith(f"credential copy not removed: {private_root}: ")


def test_detect_host_prefers_omp_over_compat_claudecode_but_keeps_claude_session():
    assert readiness.detect_host({"CLAUDECODE": "1", "OMPCODE": "1"}) == "omp"
    assert (
        readiness.detect_host({"CLAUDECODE": "1", "OMPCODE": "1", "CLAUDE_CODE_SESSION": "abc"})
        == "claude"
    )
    assert readiness.detect_host({"CLAUDECODE": "1"}) == "claude"


@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({}, ".omp/agent"),
        ({"OMP_PROFILE": "work"}, ".omp/profiles/work/agent"),
        ({"OMP_PROFILE": " work "}, ".omp/profiles/work/agent"),
        ({"PI_PROFILE": "old"}, ".omp/profiles/old/agent"),
        ({"OMP_PROFILE": "work", "PI_PROFILE": "old"}, ".omp/profiles/work/agent"),
        # An empty OMP_PROFILE selects the default profile over PI_PROFILE.
        ({"OMP_PROFILE": "", "PI_PROFILE": "old"}, ".omp/agent"),
        ({"OMP_PROFILE": "default", "PI_CODING_AGENT_DIR": "~/mine"}, "mine"),
        # A profile derives its own directory and ignores the override.
        ({"OMP_PROFILE": "work", "PI_CODING_AGENT_DIR": "/x"}, ".omp/profiles/work/agent"),
        ({"PI_CONFIG_DIR": ".foo"}, ".foo/agent"),
        ({"PI_CONFIG_DIR": "/foo"}, "foo/agent"),
        ({"PI_CONFIG_DIR": ".foo", "OMP_PROFILE": "work"}, ".foo/profiles/work/agent"),
        ({"PI_CONFIG_DIR": ".foo", "PI_CODING_AGENT_DIR": "~/mine"}, "mine"),
        # omp refuses to start with these, so no directory is made from them.
        ({"OMP_PROFILE": "../../x"}, ".omp/agent"),
        ({"OMP_PROFILE": "Work"}, ".omp/agent"),
        ({"OMP_PROFILE": "work."}, ".omp/agent"),
        ({"OMP_PROFILE": "con.txt"}, ".omp/agent"),
    ],
)
def test_omp_source_home_follows_omps_own_rules(monkeypatch, tmp_path, environ, expected):
    monkeypatch.setattr(cli_homes.Path, "home", lambda: tmp_path)
    assert cli_homes.omp_source_home(environ) == tmp_path / expected


def test_confined_omp_gets_the_profiles_login_but_not_the_profile(monkeypatch, tmp_path, registry):
    """omp ignores PI_CODING_AGENT_DIR while a profile is active, so a profile
    variable in the friend's environment would bypass its private copy."""
    monkeypatch.setattr(cli_homes.Path, "home", lambda: tmp_path)
    agent = tmp_path / ".omp/profiles/work/agent"
    agent.mkdir(parents=True)
    (agent / "agent.db").write_bytes(b"work-login")
    host = {"OMP_PROFILE": "work", "PI_PROFILE": "work", "PI_CONFIG_DIR": ".omp"}
    adapter = registry["omp"]
    assert set(host) <= set(adapter.env_pass)
    runtime = providerruntime.runtime_for("omp")
    private_root = tmp_path / "work.private"

    def confine(child_env):
        return runtime.prepare_confined(adapter, child_env, tmp_path, "/bin/omp", private_root)

    setup = confine(dict(host))
    assert set(setup.env_remove) == set(host)
    runtime.seed_before_launch(setup, host)
    assert (private_root / "omp-agent/agent.db").read_bytes() == b"work-login"
    assert runtime.cleanup_after_launch(setup) is None

    # An invalid name reaches omp, which refuses it, rather than the review
    # quietly running on the default profile's account.
    assert "OMP_PROFILE" not in confine({"OMP_PROFILE": "../x"}).env_remove


def _omp_tree(root, *logins):
    """An omp home whose agent.db at each given place holds that place's name."""
    for agent in (".omp/agent", ".omp/profiles/work/agent", "mine"):
        (root / agent).mkdir(parents=True)
        (root / agent / "models.yml").write_text(agent)
    for place in logins:
        (root / place).mkdir(parents=True, exist_ok=True)
        (root / place / "agent.db").write_text(place)


@pytest.mark.posix_only(reason="omp ignores XDG on Windows")
@pytest.mark.parametrize(
    ("environ", "logins", "login", "settings"),
    [
        # Measured with omp 19.8.14 against a local stub provider.
        ({}, [".omp/agent"], ".omp/agent", ".omp/agent"),
        ({}, ["data/omp"], "data/omp", ".omp/agent"),
        # A login left behind by `omp config init-xdg` is one omp no longer uses.
        ({}, [".omp/agent", "data/omp"], "data/omp", ".omp/agent"),
        (
            {"OMP_PROFILE": "work"},
            ["data/omp/profiles/work"],
            "data/omp/profiles/work",
            ".omp/profiles/work/agent",
        ),
        # A profile moves only once its own XDG directory exists.
        (
            {"OMP_PROFILE": "work"},
            [".omp/profiles/work/agent", "data/omp"],
            ".omp/profiles/work/agent",
            ".omp/profiles/work/agent",
        ),
        # omp ignores XDG for an agent directory other than the default one.
        ({"PI_CODING_AGENT_DIR": "~/mine"}, ["mine", "data/omp"], "mine", "mine"),
        ({"PI_CODING_AGENT_DIR": "~/.omp/agent"}, ["data/omp"], "data/omp", ".omp/agent"),
        ({"XDG_DATA_HOME": ""}, [".omp/agent", "data/omp"], ".omp/agent", ".omp/agent"),
    ],
)
def test_confined_omp_gets_the_login_omp_itself_would_use(
    monkeypatch, tmp_path, environ, logins, login, settings
):
    monkeypatch.setattr(cli_homes.Path, "home", lambda: tmp_path)
    _omp_tree(tmp_path, *logins)
    host = {"XDG_DATA_HOME": str(tmp_path / "data"), **environ}
    home = tmp_path / "x.private/omp-agent"
    setup = providerruntime.ConfinedSetup(adapter_reads=(), seeded_home=home)
    providerruntime.runtime_for("omp").seed_before_launch(setup, host)
    assert (home / "agent.db").read_text() == login
    assert (home / "models.yml").read_text() == settings


@pytest.mark.posix_only(reason="omp ignores XDG on Windows")
def test_an_xdg_omp_without_a_login_gets_none(monkeypatch, tmp_path):
    """Falling back would run the review on an account omp no longer uses."""
    monkeypatch.setattr(cli_homes.Path, "home", lambda: tmp_path)
    _omp_tree(tmp_path, ".omp/agent")
    (tmp_path / "data/omp").mkdir(parents=True)
    home = tmp_path / "x.private/omp-agent"
    setup = providerruntime.ConfinedSetup(adapter_reads=(), seeded_home=home)
    host = {"XDG_DATA_HOME": str(tmp_path / "data")}
    providerruntime.runtime_for("omp").seed_before_launch(setup, host)
    assert not (home / "agent.db").exists()
    assert (home / "models.yml").is_file()
