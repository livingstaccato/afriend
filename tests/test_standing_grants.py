"""Standing external-tool grants: user configuration and review profiles.

`--allow-external-tools` grants one run. The operator can also hold a
standing grant per provider in the user-level provider configuration, or in a
custom review profile, so a "trusted" profile grants what the default does
not. Every grant is unioned, its source is recorded, nothing under the
reviewed repository can grant, and a resume uses exactly the grants its run
recorded, each only while its source still holds it.
"""

import argparse
import json
from pathlib import Path

from e2e_helpers import _env, run_af
import pytest

from afriend import grants, providerconfig, sessionconfig
from afriend.adapters import load_adapters
from afriend.authority import (
    GRANT_SOURCE_RUN_FLAG,
    GRANT_SOURCE_USER_CONFIG,
    AuthorityPolicy,
    ExternalToolPolicy,
)
from afriend.cli import main
from afriend.cliargs import build_parser
from afriend.commands import setup
from afriend.commands.runmeta import _restore_args
from afriend.commands.runmeta_schema import CURRENT_SCHEMA_VERSION
from afriend.errors import UsageError
from afriend.paths import ADAPTER_DIR

PROFILE = "review profile trusted"


@pytest.fixture
def config_home(monkeypatch, tmp_path):
    home = tmp_path / "xdg"
    home.mkdir()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home))
    return home


@pytest.fixture
def registry():
    return load_adapters(ADAPTER_DIR)


# --- AuthorityPolicy ---------------------------------------------------------


def test_standing_grant_allows_and_names_its_source():
    policy = AuthorityPolicy(("codex",), standing_grants=(("agy", GRANT_SOURCE_USER_CONFIG),))
    assert policy.for_provider("agy") is ExternalToolPolicy.ALLOW
    assert policy.for_provider("kimi") is ExternalToolPolicy.DENY
    assert policy.grant_sources() == {
        "agy": GRANT_SOURCE_USER_CONFIG,
        "codex": GRANT_SOURCE_RUN_FLAG,
    }
    assert policy.audit_summary == "scoped-allow"
    assert AuthorityPolicy(standing_grants=(("agy", PROFILE),)).audit_summary == "scoped-allow"


def test_the_run_flag_is_the_recorded_source_when_both_grant():
    policy = AuthorityPolicy(("agy",), standing_grants=(("agy", GRANT_SOURCE_USER_CONFIG),))
    assert policy.grant_source("agy") == GRANT_SOURCE_RUN_FLAG


def test_a_global_run_flag_records_only_star_beside_a_standing_grant():
    policy = AuthorityPolicy(("*",), standing_grants=(("agy", GRANT_SOURCE_USER_CONFIG),))
    assert policy.grant_sources() == {"*": GRANT_SOURCE_RUN_FLAG}
    assert policy.effective_grants == ("*",)


def test_a_standing_grant_can_never_be_global():
    with pytest.raises(UsageError):
        AuthorityPolicy(standing_grants=(("*", GRANT_SOURCE_USER_CONFIG),))


# --- user provider configuration ---------------------------------------------


def test_provider_grant_round_trips_through_user_configuration(config_home, registry):
    providerconfig.set_external_tools("agy", True, known=registry)
    stored = json.loads((config_home / "afriend" / "config.json").read_text())
    assert stored["providers"]["agy"]["allow_external_tools"] is True
    assert providerconfig.load(registry).external_tool_grants() == ("agy",)
    providerconfig.set_external_tools("agy", False, known=registry)
    assert providerconfig.load(registry).external_tool_grants() == ()


def test_a_non_boolean_provider_grant_is_refused(config_home, registry):
    path = config_home / "afriend" / "config.json"
    path.parent.mkdir()
    path.write_text(
        json.dumps({"version": 1, "providers": {"agy": {"allow_external_tools": "yes"}}})
    )
    with pytest.raises(UsageError, match="allow_external_tools"):
        providerconfig.load(registry)


def test_providers_cli_grants_withdraws_and_lists_the_source(config_home, capsys):
    assert main(["providers", "allow-external-tools", "agy"]) == 0
    assert "afriend providers deny-external-tools agy" in capsys.readouterr().out
    assert main(["providers", "list", "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)["external_tools"]
    assert listed["agy"] == {
        "control": "uncontrolled",
        "granted": True,
        "source": GRANT_SOURCE_USER_CONFIG,
    }
    assert listed["kimi"] == {"control": "isolated-config", "granted": False, "source": None}
    assert main(["providers", "deny-external-tools", "agy"]) == 0
    capsys.readouterr()
    assert main(["providers", "list"]) == 0
    assert "agy\tenabled\tmodel: default\texternal tools: denied [uncontrolled]" in (
        capsys.readouterr().out.splitlines()
    )


# --- review profiles ---------------------------------------------------------


def test_profile_grant_is_stored_and_refuses_global_or_unknown(config_home, capsys):
    assert main(["profiles", "create", "trusted", "--base", "balanced",
                 "--allow-external-tools", "agy"]) == 0  # fmt: skip
    stored = sessionconfig.load().profiles["trusted"]
    assert stored["allow_external_tools"] == ["agy"]
    assert main(["profiles", "update", "trusted", "--allow-external-tools", "*"]) == 2
    assert main(["profiles", "update", "trusted", "--allow-external-tools", "nope"]) == 2
    assert main(["profiles", "update", "trusted", "--no-external-tools"]) == 0
    assert sessionconfig.load().profiles["trusted"]["allow_external_tools"] == []
    capsys.readouterr()


def _args(**values):
    namespace = argparse.Namespace(allow_external_tools=[], profile=None)
    for key, value in values.items():
        setattr(namespace, key, value)
    return namespace


def test_effective_policy_unions_flag_user_and_profile(config_home, registry):
    providerconfig.set_external_tools("kimi", True, known=registry)
    policy = grants.effective_policy(
        _args(
            allow_external_tools=["codex"],
            profile="trusted",
            _profile_external_tools=("agy", "kimi"),
        ),
        registry,
    )
    assert policy.grant_sources() == {
        "agy": PROFILE,
        "codex": GRANT_SOURCE_RUN_FLAG,
        "kimi": GRANT_SOURCE_USER_CONFIG,
    }
    # The flag grants alone are still what a resume must repeat.
    assert policy.allowed_providers == ("codex",)


def test_a_resume_takes_its_policy_from_the_run_not_from_current_grants(config_home, registry):
    providerconfig.set_external_tools("kimi", True, known=registry)
    recorded = AuthorityPolicy(standing_grants=(("agy", PROFILE),))
    policy = grants.effective_policy(
        _args(
            profile="trusted", _profile_external_tools=("codex",), _resume_authority_policy=recorded
        ),
        registry,
    )
    assert policy == recorded


# --- resume: exactly the recorded grants ----------------------------------------


def _resumable_run(
    tmp_path: Path, sources: dict[str, str] | None, flags: list[str], name: str = "run-test"
) -> Path:
    """A halted run waiting for its orchestrator, recording `sources`."""
    run_dir = tmp_path / name
    run_dir.mkdir()
    artifact = tmp_path / "spec.md"
    artifact.write_text("# spec\n")
    snapshot = {
        "repo_root": None,
        "commit": None,
        "tree": None,
        "artifact_path": str(artifact),
        "artifact_hash": "sha256:" + "0" * 64,
        "predecessor": None,
    }
    meta: dict[str, object] = {
        "schema_version": CURRENT_SCHEMA_VERSION,
        "lifecycle_state": "waiting-for-orchestrator",
        "invocation": {"artifact": str(artifact), "friend": [], "allow_external_tools": flags},
        "external_tool_grants": sorted(sources or dict.fromkeys(flags)),
        "roster": [],
        "snapshot": snapshot,
        "snapshot_history": [snapshot],
        "successful_friend_ids": [],
    }
    if sources is not None:
        meta["external_tool_grant_sources"] = sources
    (run_dir / "round-1").mkdir()
    (run_dir / "round-1" / "REQUEST.json").write_text(json.dumps({"question": "merge"}))
    (run_dir / "run.json").write_text(json.dumps(meta))
    return run_dir


def _resume(run_dir: Path, *flags: str) -> argparse.Namespace:
    return _restore_args(
        build_parser().parse_args(["run", "--resume", str(run_dir), "--no-progress", *flags])
    )


@pytest.fixture
def trusted_profile(config_home, capsys):
    assert main(["profiles", "create", "trusted", "--base", "balanced",
                 "--allow-external-tools", "agy"]) == 0  # fmt: skip
    capsys.readouterr()


def test_a_resume_restores_every_recorded_grant_and_nothing_newer(
    config_home, registry, trusted_profile, monkeypatch, capsys
):
    providerconfig.set_external_tools("kimi", True, known=registry)
    run_dir = _resumable_run(
        config_home.parent,
        {"agy": PROFILE, "kimi": GRANT_SOURCE_USER_CONFIG, "codex": GRANT_SOURCE_RUN_FLAG},
        ["codex"],
    )
    # Granted after the run started: not part of this run.
    providerconfig.set_external_tools("opencode", True, known=registry)

    restored = _resume(run_dir, "--allow-external-tools=codex")
    policy = restored._resume_authority_policy
    assert policy.grant_sources() == {
        "agy": PROFILE,
        "codex": GRANT_SOURCE_RUN_FLAG,
        "kimi": GRANT_SOURCE_USER_CONFIG,
    }
    assert policy.for_provider("opencode") is ExternalToolPolicy.DENY

    monkeypatch.setattr(setup, "install_abort_handlers", lambda *_args: {})
    prepared = setup.prepare_run(restored)
    assert prepared.authority_policy.grant_sources() == policy.grant_sources()
    notice = capsys.readouterr().err
    assert "external-tool grants exactly as recorded in this run" in notice
    assert f"agy ({PROFILE})" in notice
    assert "grants made since the run started are not applied" in notice


def test_a_resume_refuses_a_grant_its_source_has_withdrawn(config_home, registry, trusted_profile):
    run_dir = _resumable_run(config_home.parent, {"kimi": GRANT_SOURCE_USER_CONFIG}, [])
    with pytest.raises(UsageError, match="kimi came from the user provider configuration"):
        _resume(run_dir)
    assert main(["profiles", "update", "trusted", "--no-external-tools"]) == 0
    run_dir = _resumable_run(config_home.parent, {"agy": PROFILE}, [], name="run-profile")
    with pytest.raises(UsageError, match="no longer grants it"):
        _resume(run_dir)


def test_a_resume_refuses_an_unknown_grant_source(config_home):
    run_dir = _resumable_run(config_home.parent, {"agy": "the repository"}, [])
    with pytest.raises(UsageError, match="unknown external-tool grant source"):
        _resume(run_dir)


def test_a_global_grant_beside_a_standing_one_resumes(config_home, registry):
    providerconfig.set_external_tools("kimi", True, known=registry)
    fresh = _resumable_run(config_home.parent, {"*": GRANT_SOURCE_RUN_FLAG}, ["*"])
    policy = _resume(fresh, "--allow-external-tools=*")._resume_authority_policy
    assert policy.allows_all
    # Recorded before '*' stopped listing standing grants beside it.
    older = _resumable_run(
        config_home.parent,
        {"*": GRANT_SOURCE_RUN_FLAG, "kimi": GRANT_SOURCE_USER_CONFIG},
        ["*"],
        name="run-older",
    )
    policy = _resume(older, "--allow-external-tools=*")._resume_authority_policy
    assert policy.grant_sources() == {"*": GRANT_SOURCE_RUN_FLAG}


def test_a_run_from_before_grant_sources_resumes_on_its_flags_alone(config_home, registry):
    providerconfig.set_external_tools("kimi", True, known=registry)
    run_dir = _resumable_run(config_home.parent, None, ["codex"])
    policy = _resume(run_dir, "--allow-external-tools=codex")._resume_authority_policy
    assert policy.grant_sources() == {"codex": GRANT_SOURCE_RUN_FLAG}


def test_a_profile_granting_an_unknown_provider_is_refused(registry):
    with pytest.raises(UsageError, match="unknown"):
        grants.standing_grants(registry, providerconfig.ProviderPolicy({}), "p", ["nope"])


# --- what a run records -------------------------------------------------------


def _write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload))


def test_a_run_records_each_grant_and_its_source(tmp_path):
    env = _env()
    config = Path(env["XDG_CONFIG_HOME"]) / "afriend"
    _write_json(
        config / "config.json",
        {"version": 1, "providers": {"kimi": {"allow_external_tools": True}}},
    )
    _write_json(
        config / "session.json",
        {
            "version": sessionconfig.CONFIG_VERSION,
            "default_profile": "trusted",
            "profiles": {"trusted": {"base": "quick", "allow_external_tools": ["agy"]}},
            "review_context": {
                "enabled": True,
                "sources": "current-task",
                "automatic_combine": True,
                "ambiguity": "ask",
            },
        },
    )
    artifact = tmp_path / "spec.md"
    artifact.write_text("# spec\n")
    result = run_af(
        tmp_path,
        artifact,
        "--friend",
        "fake:good",
        "--allow-external-tools=codex",
        env_extra={"XDG_CONFIG_HOME": env["XDG_CONFIG_HOME"]},
    )
    assert result.returncode == 0, result.stderr
    run_dir = sorted((tmp_path / "runs").iterdir())[0]
    meta = json.loads((run_dir / "run.json").read_text())
    assert meta["external_tool_policy"] == "scoped-allow"
    assert meta["external_tool_grants"] == ["agy", "codex", "kimi"]
    assert meta["external_tool_grant_sources"] == {
        "agy": PROFILE,
        "codex": GRANT_SOURCE_RUN_FLAG,
        "kimi": GRANT_SOURCE_USER_CONFIG,
    }
    assert meta["invocation"]["allow_external_tools"] == ["codex"]
    report = (run_dir / "report.md").read_text()
    assert f"agy ({PROFILE})" in report
    assert f"kimi ({GRANT_SOURCE_USER_CONFIG})" in report
