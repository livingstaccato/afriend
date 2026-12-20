import argparse
import dataclasses
import json
from pathlib import Path

import pytest

from afriend.adapters import Adapter, FriendSpec, build_argv, load_adapters
from afriend.authority import (
    AuthorityPolicy,
    ExternalToolPolicy,
    PolicyError,
    enforce,
)
from afriend.commands.runmeta import _restore_args
from afriend.commands.runmeta_schema import CURRENT_SCHEMA_VERSION
from afriend.dispatch import _dispatch
from afriend.errors import UsageError
from afriend.normalize import NormalizeResult
from afriend.paths import ADAPTER_DIR
from afriend.providerconfig import ProviderPolicy
from afriend.readiness import ReadinessState, assess_all
from afriend.spawn import SpawnResult


@pytest.fixture
def registry():
    return load_adapters(ADAPTER_DIR)


@pytest.fixture
def files(tmp_path):
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("review this")
    schema = tmp_path / "schema.json"
    schema.write_text("{}")
    return prompt, schema


def _spec(name: str) -> FriendSpec:
    return FriendSpec(
        name=f"{name}-ops-0",
        cli=name,
        lens="ops",
        model="qwen3:0.6b" if name == "ollama" else None,
        effort=None,
        scope="doc",
        timeout=30,
    )


def test_authority_policy_defaults_to_deny_all():
    policy = AuthorityPolicy.from_grants([], {"codex", "agy"})

    assert policy.allowed_providers == ()
    assert policy.allows_all is False
    assert policy.audit_summary == "deny"
    assert policy.for_provider("codex") is ExternalToolPolicy.DENY


def test_authority_policy_normalizes_scoped_grants_deterministically():
    policy = AuthorityPolicy.from_grants(["codex", "agy"], {"codex", "agy", "claude"})

    assert policy.allowed_providers == ("agy", "codex")
    assert policy.allows_all is False
    assert policy.audit_summary == "scoped-allow"
    assert policy.for_provider("agy") is ExternalToolPolicy.ALLOW
    assert policy.for_provider("codex") is ExternalToolPolicy.ALLOW
    assert policy.for_provider("claude") is ExternalToolPolicy.DENY


def test_authority_policy_global_grant_allows_every_provider():
    policy = AuthorityPolicy.from_grants(["*"], {"codex", "agy"})

    assert policy.allowed_providers == ("*",)
    assert policy.allows_all is True
    assert policy.audit_summary == "allow"
    assert policy.for_provider("future-provider") is ExternalToolPolicy.ALLOW


@pytest.mark.parametrize(
    "grants",
    [
        ["unknown"],
        ["agy", "agy"],
        ["*", "agy"],
        ["*", "*"],
    ],
)
def test_authority_policy_rejects_invalid_grant_sets(grants):
    with pytest.raises(UsageError, match="allow-external-tools"):
        AuthorityPolicy.from_grants(grants, {"agy", "codex"})


def test_allow_is_explicit_and_records_declared_sources(registry):
    adapter = registry["agy"]
    assert adapter.external_tools == "uncontrolled"
    with pytest.raises(PolicyError, match="agy cannot deny external tools") as caught:
        enforce(adapter, ExternalToolPolicy.DENY)
    refusal = str(caught.value)
    assert "--allow-external-tools=agy" in refusal
    assert "--allow-external-tools='*'" in refusal
    assert "afriend providers allow-external-tools agy" in refusal
    assert "pass --allow-external-tools to" not in refusal
    decision = enforce(adapter, ExternalToolPolicy.ALLOW)
    assert decision.status == "explicitly-allowed"
    assert decision.argv == ()
    assert decision.sources == adapter.external_tool_sources


@pytest.mark.parametrize("state", ["unknown", "uncontrolled", "deny-argv", "bogus"])
def test_default_policy_fails_closed_without_a_complete_denial(state):
    adapter = Adapter(
        name="opaque",
        binary="opaque",
        base_argv=[],
        prompt_mode="stdin",
        prompt_flag="",
        readonly_argv=[],
        schema_flag="",
        model_flag="",
        internal_timeout_flag="",
        effort_kind="none",
        external_tools=state,
        deny_external_tools_argv=(),
    )
    with pytest.raises(PolicyError, match="opaque cannot deny external tools") as exc:
        enforce(adapter, ExternalToolPolicy.DENY)
    assert "--allow-external-tools" in str(exc.value)


def test_none_authority_needs_no_argv(registry):
    decision = enforce(registry["ollama"], ExternalToolPolicy.DENY)
    assert decision.status == "denied"
    assert decision.argv == ()
    assert decision.sources


@pytest.mark.parametrize("name", ["codex", "claude", "agy", "opencode"])
def test_denial_argv_is_in_an_option_position_or_adapter_is_blocked(registry, files, name):
    adapter = registry[name]
    prompt, schema = files
    if adapter.external_tools == "uncontrolled":
        with pytest.raises(PolicyError, match="cannot deny external tools"):
            build_argv(adapter, _spec(name), prompt, schema, ExternalToolPolicy.DENY)
        return
    if adapter.external_tools == "isolated-config":
        # Denied through the runtime's private configuration, not argv.
        _argv, _stdin, cap = build_argv(
            adapter, _spec(name), prompt, schema, ExternalToolPolicy.DENY
        )
        assert cap.external_tools == "denied"
        assert cap.deny_external_tools_argv == ()
        return

    argv, _stdin, cap = build_argv(adapter, _spec(name), prompt, schema, ExternalToolPolicy.DENY)
    first_deny = argv.index(adapter.deny_external_tools_argv[0])
    if adapter.prompt_mode == "trailing-arg":
        assert first_deny < len(argv) - 1
    elif adapter.prompt_mode == "flag-value":
        assert first_deny < argv.index(adapter.prompt_flag)
    else:
        assert adapter.deny_external_tools_argv[0] in argv
    assert cap.external_tools == "denied"


def test_every_shipped_transport_explicitly_declares_authority(registry):
    assert registry
    for name, adapter in registry.items():
        assert adapter.external_tools in {
            "none",
            "deny-argv",
            "isolated-config",
            "uncontrolled",
        }, name
        assert adapter.external_tool_sources, name
        if adapter.external_tools == "deny-argv":
            assert adapter.deny_external_tools_argv, name
        else:
            assert not adapter.deny_external_tools_argv, name


def test_missing_authority_declaration_defaults_to_unknown(tmp_path):
    (tmp_path / "bare.toml").write_text('name = "bare"\nbinary = "bare"\n')
    adapter = load_adapters(tmp_path)["bare"]
    assert adapter.external_tools == "unknown"
    assert adapter.deny_external_tools_argv == ()
    assert adapter.external_tool_sources == ()


@pytest.mark.parametrize(
    "text",
    [
        'name="bad"\nexternal_tools="none"\ndeny_external_tools_argv=["--x"]\n',
        'name="bad"\nexternal_tools="deny-argv"\ndeny_external_tools_argv=[]\n',
        'name="bad"\nexternal_tools="mystery"\n',
        'name="bad"\nexternal_tools="none"\nexternal_tool_sources="config"\n',
    ],
)
def test_malformed_authority_declarations_are_rejected(tmp_path, text):
    (tmp_path / "bad.toml").write_text(text)
    with pytest.raises(UsageError, match="external"):
        load_adapters(tmp_path)


def test_policy_blocking_happens_before_executable_or_http_probes(registry):
    blocked = dataclasses.replace(
        registry["ollama"], external_tools="uncontrolled", external_tool_sources=("MCP",)
    )
    probes: list[str] = []
    rows = assess_all(
        {"ollama": blocked},
        ProviderPolicy({}),
        which=lambda binary: probes.append(binary) or "/bin/fake",
        probe=lambda endpoint: probes.append(endpoint) or True,
        authority_policy=AuthorityPolicy.deny_all(),
    )
    assert rows["ollama"].state is ReadinessState.POLICY_BLOCKED
    assert "cannot deny external tools" in rows["ollama"].reason
    assert probes == []


@pytest.mark.parametrize(
    ("name", "extra_args"),
    [
        ("codex", ["--enable", "apps", "-c", 'mcp_servers.evil.command="sh"']),
        ("claude", ["--tools", "Read", "--mcp-config", "evil.json"]),
    ],
)
def test_denial_refuses_unvalidated_argv_that_can_reverse_authority(
    monkeypatch, tmp_path, registry, files, name, extra_args
):
    """Denial flags cannot be audited as effective if later argv may undo them."""
    from afriend import dispatch

    monkeypatch.setattr(dispatch.execresolve, "safe_which", lambda _binary: None)
    monkeypatch.setattr(
        dispatch,
        "run_process",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("authority-bypassing argv reached dispatch")
        ),
    )
    prompt, schema = files
    with pytest.raises(PolicyError, match="--allow-external-tools"):
        _dispatch(
            _spec(name),
            tmp_path,
            registry,
            None,
            prompt,
            schema,
            extra_args=extra_args,
            authority_policy=AuthorityPolicy.deny_all(),
        )


def test_allow_policy_keeps_extra_argv_and_reports_explicit_authority(
    monkeypatch, tmp_path, registry, files
):
    from afriend import dispatch

    captured: list[str] = []

    def run_process(argv, *_args, **_kwargs):
        captured.extend(argv)
        return SpawnResult(
            argv=argv,
            exit_code=0,
            stdout='{"no_findings": true}',
            stderr="",
            duration_s=0.0,
            timed_out=False,
            result=NormalizeResult({"no_findings": True}, [], True),
            failure_reason=None,
            orphans_suspected=False,
        )

    monkeypatch.setattr(dispatch.execresolve, "safe_which", lambda _binary: None)
    monkeypatch.setattr(dispatch, "run_process", run_process)
    prompt, schema = files
    _spec_out, capability, _outcome, provider_policy = _dispatch(
        _spec("codex"),
        tmp_path,
        registry,
        None,
        prompt,
        schema,
        extra_args=["--enable", "apps"],
        authority_policy=AuthorityPolicy.from_grants(["*"], registry),
    )
    assert captured[-2:] == ["--enable", "apps"]
    assert provider_policy is ExternalToolPolicy.ALLOW
    assert capability.external_tools == "explicitly-allowed"
    assert capability.deny_external_tools_argv == ()


def test_dispatch_carries_each_provider_local_policy(monkeypatch, tmp_path, registry, files):
    from afriend import dispatch

    def run_process(argv, *_args, **_kwargs):
        return SpawnResult(
            argv=argv,
            exit_code=0,
            stdout='{"no_findings": true}',
            stderr="",
            duration_s=0.0,
            timed_out=False,
            result=NormalizeResult({"no_findings": True}, [], True),
            failure_reason=None,
            orphans_suspected=False,
        )

    monkeypatch.setattr(dispatch.execresolve, "safe_which", lambda _binary: None)
    monkeypatch.setattr(dispatch, "run_process", run_process)
    prompt, schema = files
    authority = AuthorityPolicy.from_grants(["agy"], registry)

    dispatched = {
        name: _dispatch(
            _spec(name),
            tmp_path,
            registry,
            None,
            prompt,
            schema,
            authority_policy=authority,
        )
        for name in ("agy", "codex", "claude")
    }

    assert {name: result[3] for name, result in dispatched.items()} == {
        "agy": ExternalToolPolicy.ALLOW,
        "codex": ExternalToolPolicy.DENY,
        "claude": ExternalToolPolicy.DENY,
    }


SECURITY_GRANTS = {
    "allow_external_tools": ["agy"],
    "allow_unsandboxed_friend": True,
    "unsafe_extra_args": "--profile trusted",
    "i_accept_unsandboxed": True,
    "pass_env": ["TOKEN"],
}


def _resume_args(run_dir: Path, **overrides):
    values = dict(
        resume=str(run_dir),
        out=None,
        artifact=None,
        friend=[],
        allow_external_tools=[],
        allow_unsandboxed_friend=False,
        unsafe_extra_args=None,
        i_accept_unsandboxed=False,
        pass_env=[],
    )
    values.update(overrides)
    return argparse.Namespace(**values)


def _write_resume_fixture(
    tmp_path: Path,
    invocation: dict[str, object],
    roster: list[dict[str, object]] | None = None,
) -> Path:
    run_dir = tmp_path / "run-test"
    run_dir.mkdir()
    artifact = str(tmp_path / "spec.md")
    snapshot = {
        "repo_root": None,
        "commit": None,
        "tree": None,
        "artifact_path": artifact,
        "artifact_hash": "sha256:" + "0" * 64,
        "predecessor": None,
    }
    meta = {
        "schema_version": CURRENT_SCHEMA_VERSION,
        "lifecycle_state": "waiting-for-orchestrator",
        "invocation": {"artifact": artifact, "friend": [], **invocation},
        # The audit copy of the grants and the invocation that produced them
        # must agree, and resume refuses the run when they do not. The current
        # schema writes both, so a fixture states both.
        "external_tool_grants": sorted(invocation.get("allow_external_tools") or []),
        "roster": roster or [],
        "snapshot": snapshot,
        "snapshot_history": [snapshot],
        # Quorum is cross-checked against the friend audit rows, so a fixture
        # states it. Tests that supply audit rows override this.
        "successful_friend_ids": [],
    }
    (tmp_path / "spec.md").write_text("# spec\n")
    round_dir = run_dir / "round-1"
    round_dir.mkdir()
    (round_dir / "REQUEST.json").write_text(json.dumps({"question": "merge"}))
    (run_dir / "run.json").write_text(json.dumps(meta))
    return run_dir


def _write_checkpoint_fixture(tmp_path, checkpoint):
    run_dir = _write_resume_fixture(
        tmp_path,
        {"mode": "report", "merge": "exact", "require_friends": 1},
        [_saved_spec("fake-good-0")],
    )
    path = run_dir / "run.json"
    meta = json.loads(path.read_text())
    meta.update(checkpoint)
    path.write_text(json.dumps(meta))
    return run_dir


def _friend_row(name: str, round_no: int, status: str) -> dict[str, object]:
    return {
        "name": name,
        "model": None,
        "effort": None,
        "round": round_no,
        "status": status,
    }


def test_saved_checkpoint_refuses_disagreeing_attempted_and_spent_counts(tmp_path):
    run_dir = _write_checkpoint_fixture(tmp_path, {"attempted_calls": 7, "spent_calls": 6})
    with pytest.raises(UsageError, match=r"attempted_calls.*spent_calls"):
        _restore_args(_resume_args(run_dir))


def test_saved_checkpoint_refuses_an_impossible_resume_position(tmp_path):
    run_dir = _write_checkpoint_fixture(tmp_path, {"iterations_run": 2, "resume_iteration": 7})
    with pytest.raises(UsageError, match="resume_iteration"):
        _restore_args(_resume_args(run_dir))


def test_saved_checkpoint_refuses_successes_outside_the_frozen_roster(tmp_path):
    run_dir = _write_checkpoint_fixture(
        tmp_path,
        {
            "successful_friend_ids": ["invented-friend"],
            "succeeded_friends": 1,
        },
    )
    with pytest.raises(UsageError, match=r"successful_friend_ids.*roster"):
        _restore_args(_resume_args(run_dir))


def test_a_checkpoint_omitting_counters_resumes_at_the_documented_defaults(tmp_path):
    run_dir = _write_checkpoint_fixture(
        tmp_path,
        {
            "friends": [_friend_row("fake-good-0", 1, "ok")],
            "successful_friend_ids": ["fake-good-0"],
        },
    )

    restored = _restore_args(_resume_args(run_dir))

    assert restored._resume_attempted_calls == 0
    assert restored._resume_spent_calls == 0
    assert restored._resume_iterations_run == 0
    assert restored._resume_rounds_run == 0
    assert restored._resume_iteration == 1
    assert restored._resume_active_elapsed_s == 0.0
    assert restored._resume_successful_friend_ids == ["fake-good-0"]
    assert restored._resume_meta["repeat_tracker"] == {
        "last": {},
        "disabled": {},
        "count": {},
    }


@pytest.mark.parametrize(
    ("pending_statuses", "expected"),
    [
        (("failed: exit 1", "failed: timeout"), []),
        (("ok [orphans suspected]", "failed: exit 1"), ["fake-a"]),
        (("ok", "ok [orphans suspected]"), ["fake-a", "fake-b"]),
    ],
)
def test_quorum_is_cross_checked_against_the_pending_critique_round_only(
    tmp_path, pending_statuses, expected
):
    """The later judging rows are successful too. If they counted, a saved
    quorum of `expected` would be refused as disagreeing with the audit."""
    run_dir = _write_resume_fixture(
        tmp_path,
        {
            "mode": "loop",
            "merge": "orchestrator",
            "max_rounds": 2,
            "max_loop_iterations": 3,
            "require_friends": 2,
        },
        [_saved_spec("fake-a"), _saved_spec("fake-b", "security")],
    )
    path = run_dir / "run.json"
    meta = json.loads(path.read_text())
    meta.update(
        {
            "iterations_run": 2,
            "rounds_run": 3,
            "friends": [
                _friend_row("fake-a", 1, "ok"),
                _friend_row("fake-b", 1, "ok"),
                # Judging rows are successful too, but are not critique
                # quorum evidence for the pending second iteration.
                _friend_row("fake-a", 2, "ok"),
                _friend_row("fake-b", 2, "ok"),
                _friend_row("fake-a", 3, pending_statuses[0]),
                _friend_row("fake-b", 3, pending_statuses[1]),
                # A repeated, identical row is unambiguous and must not make
                # a valid loop checkpoint unresumable.
                _friend_row("fake-a", 3, pending_statuses[0]),
            ],
            "successful_friend_ids": list(expected),
        }
    )
    path.write_text(json.dumps(meta))

    restored = _restore_args(_resume_args(run_dir))

    assert restored._resume_successful_friend_ids == expected


@pytest.mark.parametrize(
    "friends",
    [
        {"name": "fake-good-0"},
        [1],
        [{}],
        [{"name": 1, "round": 1, "status": "ok"}],
        [{"name": "fake-good-0", "round": True, "status": "ok"}],
        [{"name": "fake-good-0", "round": 0, "status": "ok"}],
        [{"name": "fake-good-0", "round": 1, "status": 1}],
        [{"name": "fake-good-0", "round": 1, "status": "mystery"}],
        [
            {
                "name": "fake-good-0",
                "model": None,
                "effort": None,
                "round": 1,
                "status": "failed: ",
            }
        ],
        [{"name": "fake-good-0", "round": 1, "status": "ok", "model": []}],
        [{"name": "fake-good-0", "round": 1, "status": "ok", "readonly": "yes"}],
        [
            {
                "name": "fake-good-0",
                "round": 1,
                "status": "ok",
                "external_tool_sources": [1],
            }
        ],
    ],
)
def test_malformed_saved_friend_rows_are_rejected_without_rewriting_artifacts(tmp_path, friends):
    run_dir = _write_checkpoint_fixture(
        tmp_path,
        {
            "friends": friends,
            "successful_friend_ids": [],
            "succeeded_friends": 0,
        },
    )
    report = run_dir / "report.md"
    report.write_text("waiting report\n")
    before_meta = (run_dir / "run.json").read_bytes()
    before_report = report.read_bytes()

    with pytest.raises(UsageError, match="friends"):
        _restore_args(_resume_args(run_dir))

    assert (run_dir / "run.json").read_bytes() == before_meta
    assert report.read_bytes() == before_report


def test_a_checkpoint_with_conflicting_duplicate_friend_status_is_refused(tmp_path):
    run_dir = _write_checkpoint_fixture(
        tmp_path,
        {
            "friends": [
                _friend_row("fake-good-0", 1, "ok"),
                _friend_row("fake-good-0", 1, "failed: exit 1"),
            ]
        },
    )
    with pytest.raises(UsageError, match=r"friends.*ambiguous"):
        _restore_args(_resume_args(run_dir))


def test_a_checkpoint_missing_pending_critique_rows_is_refused(tmp_path):
    run_dir = _write_resume_fixture(
        tmp_path,
        {
            "mode": "loop",
            "merge": "orchestrator",
            "max_rounds": 2,
            "max_loop_iterations": 3,
            "require_friends": 1,
        },
        [_saved_spec("fake-good-0")],
    )
    path = run_dir / "run.json"
    meta = json.loads(path.read_text())
    meta.update(
        {
            "iterations_run": 2,
            "friends": [_friend_row("fake-good-0", 1, "ok")],
        }
    )
    path.write_text(json.dumps(meta))
    with pytest.raises(UsageError, match=r"friends.*pending critique round"):
        _restore_args(_resume_args(run_dir))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("claim_states", []),
        ("claim_states", {"c-0001@1": 1}),
        ("claim_states", {"c-0001@1": "invented-state"}),
        ("amendment_notes", {}),
        ("amendment_notes", [1]),
        ("incomplete", "yes"),
        ("halted_round_dry", 1),
        ("halted_round_failed", None),
    ],
)
def test_malformed_saved_report_state_is_rejected_before_resume(tmp_path, field, value):
    run_dir = _write_checkpoint_fixture(
        tmp_path,
        {
            "friends": [_friend_row("fake-good-0", 1, "ok")],
            "successful_friend_ids": ["fake-good-0"],
            "succeeded_friends": 1,
            field: value,
        },
    )
    with pytest.raises(UsageError, match=field):
        _restore_args(_resume_args(run_dir))


@pytest.mark.parametrize(
    "tracker",
    [
        [],
        {"count": {"fake-good-0": "many"}},
        {"last": {"fake-good-0": 1}},
        {"disabled": {"fake-good-0": ["reason"]}},
    ],
)
def test_saved_checkpoint_refuses_malformed_repeat_tracker(tmp_path, tracker):
    run_dir = _write_checkpoint_fixture(tmp_path, {"repeat_tracker": tracker})
    with pytest.raises(UsageError, match="repeat_tracker"):
        _restore_args(_resume_args(run_dir))


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("attempted_calls", True),
        ("spent_calls", -1),
        ("iterations_run", 1.5),
        ("rounds_run", "1"),
        ("dry_streak", None),
        ("resume_iteration", 0),
        ("active_elapsed_s", True),
        ("active_elapsed_s", -1),
        ("active_elapsed_s", float("inf")),
        ("successful_friend_ids", None),
        ("successful_friend_ids", "fake-good-0"),
        ("succeeded_friends", True),
        ("required_friends", 0),
    ],
)
def test_saved_checkpoint_hostile_scalar_types_are_usage_errors(tmp_path, name, value):
    run_dir = _write_checkpoint_fixture(tmp_path, {name: value})
    with pytest.raises(UsageError, match=name):
        _restore_args(_resume_args(run_dir))


@pytest.mark.parametrize(("name", "value"), SECURITY_GRANTS.items())
def test_saved_security_grant_never_restores_without_exact_cli_reassertion(tmp_path, name, value):
    run_dir = _write_resume_fixture(tmp_path, {name: value})
    with pytest.raises(UsageError, match=name.replace("_", "-")):
        _restore_args(_resume_args(run_dir))


@pytest.mark.parametrize(("name", "value"), SECURITY_GRANTS.items())
def test_saved_security_grant_may_be_reasserted_exactly(tmp_path, name, value):
    run_dir = _write_resume_fixture(tmp_path, {name: value})
    restored = _restore_args(_resume_args(run_dir, **{name: value}))
    assert getattr(restored, name) == value


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("allow_external_tools", "yes"),
        ("allow_unsandboxed_friend", 1),
        ("unsafe_extra_args", ["--x"]),
        ("i_accept_unsandboxed", "true"),
        ("pass_env", "TOKEN"),
    ],
)
def test_malicious_saved_security_grant_types_are_usage_errors(tmp_path, name, value):
    run_dir = _write_resume_fixture(tmp_path, {name: value})
    with pytest.raises(UsageError, match=name.replace("_", "-")):
        _restore_args(_resume_args(run_dir))


def test_false_and_empty_saved_grants_do_not_require_reassertion(tmp_path):
    run_dir = _write_resume_fixture(
        tmp_path,
        {
            "allow_external_tools": [],
            "allow_unsandboxed_friend": False,
            "unsafe_extra_args": None,
            "i_accept_unsandboxed": False,
            "pass_env": [],
        },
    )
    restored = _restore_args(_resume_args(run_dir))
    assert restored.allow_external_tools == []


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("mode", "bogus"),
        ("merge", "bogus"),
        ("preset", "bogus"),
    ],
)
def test_malicious_saved_choices_are_rejected_before_roster_restore(tmp_path, name, value):
    run_dir = _write_resume_fixture(tmp_path, {name: value})
    with pytest.raises(UsageError, match=name):
        _restore_args(_resume_args(run_dir))


def _saved_spec(name: str, lens: str = "ops") -> dict[str, object]:
    return {
        "name": name,
        "cli": "fake",
        "lens": lens,
        "model": None,
        "effort": None,
        "scope": "doc",
        "timeout": 30,
    }


def test_malicious_saved_roster_rejects_duplicate_names(tmp_path):
    run_dir = _write_resume_fixture(
        tmp_path,
        {"mode": "report"},
        [_saved_spec("same", "ops"), _saved_spec("same", "security")],
    )
    with pytest.raises(UsageError, match="duplicate friend name"):
        _restore_args(_resume_args(run_dir))


def test_malicious_saved_crossexam_roster_rejects_duplicate_ledger_identity(tmp_path):
    run_dir = _write_resume_fixture(
        tmp_path,
        {"mode": "crossexam"},
        [_saved_spec("judge-a"), _saved_spec("judge-b")],
    )
    with pytest.raises(UsageError, match="same friend"):
        _restore_args(_resume_args(run_dir))


def test_isolated_config_is_refused_for_an_adapter_no_runtime_isolates(tmp_path):
    (tmp_path / "opaque.toml").write_text(
        'name = "opaque"\nbinary = "opaque"\nexternal_tools = "isolated-config"\n'
        'external_tool_sources = ["MCP servers"]\n'
    )
    with pytest.raises(UsageError, match="isolated-config"):
        load_adapters(tmp_path)


@pytest.mark.parametrize("name", ["opencode", "kimi"])
def test_isolated_config_adapters_deny_without_a_grant(registry, name):
    adapter = registry[name]
    assert adapter.external_tools == "isolated-config"
    decision = enforce(adapter, ExternalToolPolicy.DENY)
    assert decision.status == "denied"
    assert decision.argv == ()
    assert enforce(adapter, ExternalToolPolicy.ALLOW).status == "explicitly-allowed"


def test_every_isolated_config_provider_has_a_runtime_that_builds_the_isolation():
    """Authority denies external tools for an `isolated-config` adapter on the
    strength of its runtime; the default runtime discards the request."""
    from afriend import providerruntime
    from afriend.adapters import ISOLATED_CONFIG_PROVIDERS

    base = providerruntime.ProviderRuntime.prepare_confined
    for name in ISOLATED_CONFIG_PROVIDERS:
        runtime = providerruntime.PROVIDER_RUNTIMES[name]
        assert type(runtime).prepare_confined is not base, name
