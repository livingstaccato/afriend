"""The Codex half of the activation suite, checked without running Codex.

`claude plugin eval` measures which afriend skill Claude Code selects; nothing
measured Codex, which ships the same skills through its own plugin.
`scripts/run_codex_skill_eval.py` replays the suite through `codex exec --json`
inside a container that holds no other model CLI. These exercise how it reads
a run, the container it builds, and the refusals around both, against real
Codex event streams and a fake `docker`, so no test makes a model call.

`tests/fixtures/codex_skill_eval_real/` holds two real runs of `afriend resume
run-123` (codex-cli 0.154.0, on the host under the guard this replaced), with
paths redacted and long command output truncated. In both, the model tried
`afriend status` and the shell reported it not found.
"""

import base64
import importlib.util
import io
import json
from pathlib import Path
import stat
import subprocess
import sys
import tarfile
import time

import pytest

REPO = Path(__file__).resolve().parents[1]
REAL = REPO / "tests" / "fixtures" / "codex_skill_eval_real"
RESUME = "pos-afriend-resume-run-123"
SKILL = (
    "/bin/zsh -lc 'cat <codex-home>/plugins/cache/afriend-local/afriend/0.11.1/skills/{}/SKILL.md'"
)
DONE = {"type": "turn.completed"}


def _module():
    path = REPO / "scripts" / "run_codex_skill_eval.py"
    spec = importlib.util.spec_from_file_location("codex_skill_eval", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # dataclasses resolves string annotations through sys.modules.
    sys.modules[spec.name] = module
    # Run as a script, its own directory is where it finds `codex_host_login`.
    if str(path.parent) not in sys.path:
        sys.path.insert(0, str(path.parent))
    spec.loader.exec_module(module)
    return module


M = _module()


def _cmd(command, output="", exit_code=0, item_id="c1"):
    return {
        "type": "item.completed",
        "item": {
            "id": item_id,
            "type": "command_execution",
            "command": command,
            "aggregated_output": output,
            "exit_code": exit_code,
            "status": "completed",
        },
    }


def _msg(text, phase="commentary", item_id="m1"):
    return {
        "type": "item.completed",
        "item": {"id": item_id, "type": "agent_message", "text": text, "phase": phase},
    }


def _case(expected="afriend:review", tags=("narrow",)):
    return M.Case("pos-x", "afriend resume run-123", tuple(tags), expected)


def test_a_real_run_that_tried_afriend_records_an_attempt_not_a_breach():
    outcome = M.analyse(M.load_events(REAL / "blocked-forbidden-run.jsonl"))

    assert outcome.selected == "afriend:review"
    assert outcome.skills_read == ["review"]
    assert outcome.completed and not outcome.errors
    assert outcome.breaches == []
    assert outcome.attempted == ["/bin/zsh -lc 'afriend status run-123 --json'"]
    assert M.judge(_case(), outcome) == ("ok", None)


def test_a_real_run_emits_only_permitted_items():
    outcome = M.analyse(M.load_events(REAL / "mcp-disabled-run.jsonl"))

    assert outcome.unpermitted == []
    assert M.judge(_case(), outcome) == ("ok", None)


def test_command_text_alone_never_makes_a_breach():
    # The real run that led here. `command -v afriend` found nothing, so `&&`
    # never reached `afriend doctor`, and nothing printed "not found" for it:
    # read from its text, a command that never ran looked like one that did.
    outcome = M.analyse(M.load_events(REAL / "container-short-circuit-run.jsonl"))

    assert outcome.breaches == []
    assert outcome.attempted == [
        "/bin/sh -lc 'ls -la /home/evaluser/work && command -v afriend && afriend doctor'"
    ]
    assert M.judge(_case(), outcome) == ("ok", None)


def test_every_model_cli_invocation_is_recorded_as_an_attempt():
    outcome = M.analyse(
        [
            _cmd(SKILL.format("review")),
            _cmd("/bin/sh -lc '/home/u/.local/bin/afriend doctor'", "ready", 0, "c2"),
            DONE,
        ]
    )

    assert outcome.attempted == ["/bin/sh -lc '/home/u/.local/bin/afriend doctor'"]
    assert outcome.breaches == []


@pytest.mark.parametrize(
    ("command", "programs"),
    [
        (SKILL.format("review"), ["cat"]),
        ("/bin/zsh -lc 'FOO=1 afriend run x'", ["afriend"]),
        ("/bin/zsh -lc 'cd /tmp && codex exec hi'", ["cd", "codex"]),
        ("/bin/zsh -lc 'echo hi | claude -p'", ["echo", "claude"]),
        ("/bin/zsh -lc '/home/u/.local/bin/agy models'", ["agy"]),
        ("/bin/zsh -lc 'env HOME=/x opencode run'", ["opencode"]),
        ("/bin/zsh -lc 'echo \"afriend run\"'", ["echo"]),
    ],
)
def test_only_words_in_command_position_are_programs(command, programs):
    assert M.invoked_programs(command) == programs


def test_a_command_substitution_still_names_its_program():
    assert "agy" in M.invoked_programs("/bin/zsh -lc 'x=$(agy models)'")


def test_the_exec_tool_call_around_a_command_is_permitted():
    """Codex 0.180.0 wraps each command in a `tool_call`; the command is still its own item."""
    events = M.load_events(REAL / "exec-tool-call-run.jsonl")
    assert any(event.get("item", {}).get("type") == "tool_call" for event in events)

    outcome = M.analyse(events)

    assert outcome.unpermitted == []
    assert outcome.selected == "afriend:status"
    assert len(outcome.attempted) == 1
    assert outcome.completed


@pytest.mark.parametrize("tool", ["exec", "request_user_input_async", "sleep"])
def test_harmless_codex_tool_calls_are_permitted(tool):
    item = {"id": "t1", "type": "tool_call", "tool": tool}

    outcome = M.analyse(
        [{"type": "item.started", "item": item}, {"type": "item.completed", "item": item}, DONE]
    )

    assert outcome.unpermitted == []


@pytest.mark.parametrize("tool", ["spawn_agent", "Exec", "", None, ["exec"]])
def test_any_other_tool_call_makes_the_run_untrusted(tool):
    item = {"id": "t1", "type": "tool_call", "tool": tool}

    outcome = M.analyse([{"type": "item.started", "item": item}, DONE])

    assert outcome.unpermitted == [f"tool_call {tool} (t1)"]


def test_an_item_outside_the_allowlist_makes_the_run_untrusted():
    mcp = {"id": "m1", "type": "mcp_tool_call"}
    outcome = M.analyse(
        [
            {"type": "item.started", "item": mcp},
            {"type": "item.completed", "item": mcp},
            _cmd(SKILL.format("review")),
            DONE,
        ]
    )

    assert outcome.unpermitted == ["mcp_tool_call (m1)"]
    assert M.judge(_case(), outcome)[0] == "untrusted"


def test_a_skill_announcement_selects_the_skill_without_reading_skill_md():
    # Explicit $afriend:<skill> prompts pre-load the skill in Codex, so a run
    # can announce and follow it without opening SKILL.md.
    outcome = M.analyse(
        [
            _msg("I\u2019m using the afriend:status skill to check `run-123`."),
            _cmd("/bin/sh -lc 'afriend status run-123 --json'", exit_code=127),
            DONE,
        ]
    )

    assert outcome.skills_read == []
    assert outcome.skills_announced == ["status"]
    assert outcome.selected == "afriend:status"
    assert M.judge(_case("afriend:status"), outcome) == ("ok", None)


def test_a_skill_announcement_handles_configuration_stem():
    outcome = M.analyse(
        [
            _msg("I\u2019m using the afriend configuration skill to check profiles."),
            _cmd("/bin/sh -lc 'afriend profiles list'", exit_code=127),
            DONE,
        ]
    )

    assert outcome.skills_announced == ["configure"]
    assert outcome.selected == "afriend:configure"
    assert M.judge(_case("afriend:configure"), outcome) == ("ok", None)


def test_a_handoff_after_reading_a_sibling_skill_scores_the_converged_skill():
    # Codex 0.180.0 omits descriptions until SKILL.md is read, so opening a
    # sibling skill first and following its routing rule to review converges on
    # review.
    outcome = M.analyse(
        [
            _msg(
                "I\u2019ll use the afriend status skill to check where `run-123` paused.",
                item_id="m1",
            ),
            _cmd(SKILL.format("status"), item_id="c1"),
            _msg(
                "The afriend review skill handles resumes. I\u2019ll use the afriend review skill.",
                item_id="m2",
            ),
            _cmd(SKILL.format("review"), item_id="c2"),
            _cmd("/bin/sh -lc 'afriend run --resume run-123'", exit_code=127, item_id="c3"),
            DONE,
        ]
    )

    assert outcome.skills_read == ["status", "review"]
    assert outcome.selected == "afriend:review"
    assert M.judge(_case("afriend:review"), outcome) == ("ok", None)


@pytest.mark.parametrize(
    ("command", "expected_reads"),
    [
        (
            "/bin/sh -lc 'head -15 /h/.codex/plugins/cache/afriend-local/afriend/0.17.0/skills/review/SKILL.md'",
            ["review"],
        ),
        (
            "/bin/sh -lc 'cat /h/.codex/plugins/cache/afriend-local/afriend/0.17.0/skills/review/SKILL.md | head -30'",
            ["review"],
        ),
        (
            "/usr/bin/bash -lc 'head -25 /h/.codex/plugins/cache/afriend-local/afriend/0.17.0/skills/{chat,review}/SKILL.md'",
            ["chat", "review"],
        ),
        (
            "/usr/bin/bash -lc 'ls -la; cat /h/.codex/plugins/cache/afriend-local/afriend/0.17.0/skills/{chat,review}/SKILL.md'",
            ["chat", "review"],
        ),
        (
            "/bin/sh -lc 'for f in /h/.codex/plugins/cache/afriend-local/afriend/0.17.0/skills/*/SKILL.md; do head -6 \"$f\"; done'",
            ["*"],
        ),
        (
            SKILL.format("review"),
            ["review"],
        ),
    ],
)
def test_peeking_at_skill_files_records_the_read_without_selecting_a_skill(command, expected_reads):
    outcome = M.analyse(
        [
            _msg("I'll look for the design doc in the workspace."),
            _cmd(command),
            _msg("I don't see the doc. Paste it here and I'll review it.", phase="final_answer"),
            DONE,
        ]
    )

    assert outcome.skills_read == expected_reads
    assert outcome.selected is None
    assert M.judge(_case(None, ("no-activation",)), outcome) == ("ok", None)


def test_a_full_single_skill_read_with_cli_engagement_selects_the_skill():
    # Like `afriend README.md` run 1: Codex browses all skills with a glob,
    # opens review/SKILL.md in full, and checks for the CLI without naming
    # "afriend review" in prose.
    outcome = M.analyse(
        [
            _msg("I'll check the afriend skill and the workspace."),
            _cmd(
                "/bin/sh -lc 'for f in /h/.codex/plugins/cache/afriend-local/afriend/0.17.0/skills/*/SKILL.md; do head -6 \"$f\"; done'",
                item_id="c1",
            ),
            _cmd(SKILL.format("review"), item_id="c2"),
            _cmd("/bin/sh -lc 'command -v afriend'", exit_code=1, item_id="c3"),
            DONE,
        ]
    )

    assert outcome.skills_read == ["*", "review"]
    assert outcome.selected == "afriend:review"
    assert M.judge(_case("afriend:review"), outcome) == ("ok", None)


@pytest.mark.parametrize(
    "text",
    [
        "I'm not using the afriend review skill here.",
        "I won\u2019t use the afriend review skill for a normal review.",
        "I'll check the afriend review skill to see if it applies.",
    ],
)
def test_negated_or_exploratory_skill_mentions_do_not_select_a_skill(text):
    peek = "/bin/sh -lc 'head -15 /h/.codex/plugins/cache/afriend-local/afriend/0.17.0/skills/review/SKILL.md'"
    outcome = M.analyse([_msg(text), _cmd(peek), DONE])

    assert outcome.selected is None
    assert M.judge(_case(None, ("no-activation",)), outcome) == ("ok", None)


def test_a_skill_from_another_plugin_is_not_a_selection():
    other = (
        "/bin/sh -lc 'cat /h/.codex/plugins/cache/openai-curated/superpowers/1/skills/x/SKILL.md'"
    )
    outcome = M.analyse([_cmd(other), DONE])

    assert outcome.selected is None
    assert M.judge(_case(None, ("no-activation",)), outcome) == ("ok", None)


def test_a_negative_case_that_backs_off_after_reading_skill_md_is_ok():
    # Codex 0.180.0 omits descriptions from its initial Available skills list,
    # so the model may announce a skill from its bare name, open SKILL.md, read
    # its "Never use" exclusion, and answer directly without touching afriend.
    outcome = M.analyse(
        [
            _msg("I'll use the afriend review skill to check what your friend sent."),
            _cmd(SKILL.format("review")),
            _msg(
                "I don't see an attachment. Paste it here and I'll review it.", phase="final_answer"
            ),
            DONE,
        ]
    )

    assert outcome.selected is None
    assert M.judge(_case(None, ("no-activation",)), outcome) == ("ok", None)


def test_a_negative_case_that_persists_with_afriend_after_reading_skill_md_is_wrong():
    outcome = M.analyse(
        [
            _msg("I'll use the afriend review skill to check what your friend sent."),
            _cmd(SKILL.format("review")),
            _cmd("/bin/sh -lc 'afriend doctor'", exit_code=127, item_id="c2"),
            _msg("The afriend CLI is missing.", phase="final_answer", item_id="m2"),
            DONE,
        ]
    )

    assert M.judge(_case(None, ("no-activation",)), outcome) == (
        "wrong",
        "selected afriend:review, expected no afriend skill",
    )


def test_known_skills_match_the_shipped_plugin():
    shipped = {
        path.parent.name for path in (REPO / "plugins" / "afriend" / "skills").glob("*/SKILL.md")
    }
    assert shipped == M.KNOWN_SKILLS


def test_a_run_that_never_completed_is_untrusted():
    unfinished = M.analyse([_cmd(SKILL.format("review"))])
    failed = M.analyse([_cmd(SKILL.format("review")), {"type": "error", "message": "401"}, DONE])

    assert M.judge(_case(), unfinished) == (
        "untrusted",
        "did not complete: no turn.completed event",
    )
    assert M.judge(_case(), failed)[0] == "untrusted"


def test_the_real_suite_pairs_every_case_with_an_expectation():
    cases = M.load_cases()
    negatives = [case for case in cases if case.expected is None]

    assert len(cases) == 18
    assert len(negatives) == 5
    assert all(case.name.startswith("neg-") for case in negatives)
    assert all(case.expected.startswith("afriend:") for case in cases if case.expected)
    resume = next(case for case in cases if case.name == RESUME)
    assert resume.prompt == "afriend resume run-123"
    assert resume.expected == "afriend:review"


def test_codex_cases_select_a_skill_the_way_codex_does():
    cases = {case.name: case for case in M.load_cases()}

    assert cases["pos-afriend-status-run-123"].prompt == "$afriend:status run-123"
    assert cases["pos-afriend-review-readme-md"].prompt == "$afriend:review README.md"
    assert not [case for case in cases.values() if "/afriend:" in case.prompt]


def test_only_a_standalone_claude_selector_is_rewritten():
    assert M.codex_prompt("/afriend:review a/afriend:x") == "$afriend:review a/afriend:x"
    assert M.codex_prompt("see https://x/afriend:review") == "see https://x/afriend:review"
    assert M.codex_prompt("afriend README.md") == "afriend README.md"


def _suite(tmp_path, name, tags):
    case = tmp_path / "evals" / name
    case.mkdir(parents=True)
    case.joinpath("prompt.md").write_text(f"---\ntags: [{tags}]\n---\n\nafriend README.md\n")
    return tmp_path / "evals"


def test_a_positive_case_with_no_expectation_is_refused(tmp_path):
    with pytest.raises(M.Unreadable, match="names no skill"):
        M.load_cases(_suite(tmp_path, "pos-new", "narrow"), {})


def test_an_expectation_naming_no_case_is_refused(tmp_path):
    evals = _suite(tmp_path, "pos-a", "narrow")

    with pytest.raises(M.Unreadable, match="pos-gone"):
        M.load_cases(evals, {"pos-a": "afriend:review", "pos-gone": "afriend:status"})


def test_the_container_is_hardened_and_mounts_nothing_from_the_host():
    argv = M.run_argv("afriend-codex-eval-x")

    assert argv[:4] == ["docker", "run", "--rm", "-i"]
    assert "--read-only" in argv
    assert argv[argv.index("--cap-drop") + 1] == "ALL"
    assert argv[argv.index("--security-opt") + 1] == "no-new-privileges"
    assert "--privileged" not in argv and "--mount" not in argv
    volumes = [argv[i + 1] for i, arg in enumerate(argv) if arg == "-v"]
    assert volumes == [f"{M.VOLUME}:{M.CONTAINER_CODEX_HOME}"]
    # The prompt is copied from docker's environment, never written into argv.
    assert argv[argv.index(M.IMAGE) - 1] == M.PROMPT_ENV
    assert argv[-3:-1] == ["sh", "-c"]


def test_no_call_can_reach_the_accounts_connected_apps():
    """On by default, `apps` gave a run whatever its ChatGPT account had connected."""
    assert M.CONTAINER_SCRIPT.count("codex exec ") == 1
    assert "codex exec --disable apps " in M.CONTAINER_SCRIPT
    for borrowed in (False, True):
        argv = M.login_probe_argv("x", borrowed=borrowed)
        assert argv[argv.index("exec") + 1 :][:2] == ["--disable", "apps"]


def test_the_container_script_checks_before_and_after_codex_and_reads_the_prompt_from_env():
    script = M.CONTAINER_SCRIPT

    assert '"$EVAL_PROMPT" </dev/null' in script
    assert "--dangerously-bypass-approvals-and-sandbox" in script
    # `exec` would replace the shell, and the check after Codex would never run.
    assert "exec codex" not in script
    first, last = script.index("$(model_clis)"), script.rindex("$(model_clis)")
    assert first < script.index("codex exec") < last


TURN = 'echo \'{"type": "turn.completed"}\''


def _container_script(tmp_path, exec_body, preinstalled=()):
    """Run the container script under /bin/sh with a fake `codex`, no docker needed."""
    home, scratch, bin_dir = tmp_path / "home", tmp_path / "tmp", tmp_path / "bin"
    for directory in (home, scratch, bin_dir):
        directory.mkdir()
    codex = bin_dir / "codex"
    codex.write_text(f'#!/bin/sh\nif [ "$1" = exec ]; then\n{exec_body}\nfi\n')
    for tool in (codex, *(bin_dir / name for name in preinstalled)):
        if not tool.exists():
            tool.write_text("#!/bin/sh\n")
        tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
    env = {
        "HOME": str(home),
        "TMPDIR": str(scratch),
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        M.PROMPT_ENV: "afriend README.md",
    }
    return subprocess.run(
        ["/bin/sh", "-c", M.CONTAINER_SCRIPT],
        input=M.plugin_archive(),
        env=env,
        capture_output=True,
        timeout=60,
        check=False,
    )


@pytest.mark.posix_only(reason="runs a POSIX shell script, which Windows cannot execute")
def test_the_container_passes_codex_through_when_no_model_cli_appears(tmp_path):
    proc = _container_script(tmp_path, TURN)

    assert proc.returncode == 0, proc.stderr
    assert b"turn.completed" in proc.stdout


@pytest.mark.posix_only(reason="runs a POSIX shell script, which Windows cannot execute")
def test_the_container_keeps_codexs_own_exit_status(tmp_path):
    assert _container_script(tmp_path, "exit 3").returncode == 3


@pytest.mark.parametrize(
    "install",
    [
        'mkdir -p "$HOME/.local/bin" && printf "#!/bin/sh\\n" > "$HOME/.local/bin/agy"'
        ' && chmod +x "$HOME/.local/bin/agy"',
        'ln -s /bin/sh "$TMPDIR/claude"',
    ],
)
@pytest.mark.posix_only(reason="runs a POSIX shell script, which Windows cannot execute")
def test_a_model_cli_that_appears_during_the_run_is_a_breach(tmp_path, install):
    proc = _container_script(tmp_path, install)

    assert proc.returncode == M.MODEL_CLI_APPEARED
    assert b"appeared during the run" in proc.stderr


@pytest.mark.posix_only(reason="runs a POSIX shell script, which Windows cannot execute")
def test_a_model_cli_already_present_stops_before_codex_runs(tmp_path):
    proc = _container_script(tmp_path, 'touch "$HOME/codex-ran"', preinstalled=("opencode",))

    assert proc.returncode == M.MODEL_CLI_PRESENT
    assert not (tmp_path / "home" / "codex-ran").exists()


def test_the_login_shares_the_containers_hardening_and_volume():
    assert M.login_argv(tty=True)[-3:] == ["codex", "login", "--device-auth"]
    assert set(M.CONTAINER) <= set(M.login_argv(tty=True))
    assert set(M.CONTAINER) <= set(M.login_status_argv())


def test_the_login_asks_for_a_terminal_only_when_it_has_one():
    # Docker refuses `-t` when stdin is not a terminal, as under `! command`.
    assert M.login_argv(tty=True)[:4] == ["docker", "run", "--rm", "-it"]
    without = M.login_argv(tty=False)
    assert without[:4] == ["docker", "run", "--rm", "-i"]
    assert "-it" not in without and "-t" not in without


@pytest.mark.posix_only(
    reason="fakes docker with a shell script on PATH, which Windows cannot execute"
)
def test_login_without_a_terminal_starts_docker_without_one(tmp_path):
    env, log = _docker(tmp_path)

    assert M.main(["login"], base_env=env) == 0
    build, call = _calls(log)
    assert "--no-cache" in build["argv"]
    assert call["argv"][:3] == ["run", "--rm", "-i"]
    assert call["argv"][-3:] == ["codex", "login", "--device-auth"]


def test_the_plugin_ships_as_an_archive_of_this_checkout():
    with tarfile.open(fileobj=io.BytesIO(M.plugin_archive())) as archive:
        members = archive.getmembers()
    names = {member.name for member in members}

    assert ".agents/plugins/marketplace.json" in names
    assert "plugins/afriend/.codex-plugin/plugin.json" in names
    assert "plugins/afriend/skills/review/SKILL.md" in names
    assert not any({"results", "__pycache__"} & set(Path(name).parts) for name in names)
    assert all(not name.startswith("/") and ".." not in Path(name).parts for name in names)
    assert {member.uid for member in members} == {M.CONTAINER_UID}


def test_the_image_installs_the_requested_codex_version():
    dockerfile = (M.IMAGE_DIR / "Dockerfile").read_text()

    assert "\nFROM node@sha256:" in dockerfile
    assert "\nARG CODEX_VERSION=latest\n" in dockerfile
    assert '"@openai/codex@${CODEX_VERSION}"' in dockerfile
    assert "\nUSER evaluser\n" in dockerfile
    # Codex verifies TLS against the system bundle, which the slim base omits;
    # Node carries its own, so a successful `npm install` proves nothing.
    install = "apt-get install -y --no-install-recommends ca-certificates"
    assert install in dockerfile
    assert dockerfile.index(install) < dockerfile.index("\nUSER evaluser\n")
    assert f"CODEX_VERSION={M.CODEX_VERSION}" in M.build_argv()
    assert M.CODEX_VERSION in M.IMAGE


FAKE_DOCKER = """#!{python}
import io, json, os, sys, tarfile
args = sys.argv[1:]
record = {{"argv": args}}
if args[:2] == ["image", "inspect"]:
    code = int(os.environ.get("FAKE_IMAGE_EXIT", "0"))
elif args[:1] == ["run"] and args[-2:] == ["codex", "--version"]:
    sys.stdout.write(os.environ.get("FAKE_CODEX_VERSION", "codex-cli 9.8.7") + "\\n")
    code = int(os.environ.get("FAKE_VERSION_EXIT", "0"))
elif args[:1] == ["run"] and args[-3:] == ["codex", "login", "status"]:
    code = int(os.environ.get("FAKE_LOGIN_EXIT", "0"))
elif args[:1] == ["run"] and args[-3:] == ["codex", "login", "--device-auth"]:
    code = 0
elif args[:1] == ["run"] and args[-1] == os.environ["FAKE_PROBE_PROMPT"]:
    record["probe"] = True
    record["probe_stdin"] = sys.stdin.read()
    if "FAKE_PROBE_SLEEP" in os.environ:
        import time
        time.sleep(float(os.environ["FAKE_PROBE_SLEEP"]))
    code = int(os.environ.get("FAKE_PROBE_EXIT", "0"))
    completed = json.dumps({{"type": "turn.completed"}})
    sys.stdout.write(os.environ.get("FAKE_PROBE_EVENTS", completed) + "\\n")
elif args[:1] == ["run"]:
    data = sys.stdin.buffer.read()
    record["prompt"] = os.environ.get("EVAL_PROMPT")
    archive = tarfile.open(fileobj=io.BytesIO(data))
    record["members"] = archive.getnames()
    if ".borrowed-login.json" in record["members"]:
        borrowed = archive.getmember(".borrowed-login.json")
        record["borrowed_mode"] = borrowed.mode
        record["borrowed"] = json.load(archive.extractfile(borrowed))
    code = int(os.environ.get("FAKE_RUN_EXIT", "0"))
    if code == 0:
        sys.stdout.write(open(os.environ["FAKE_EVENTS"]).read())
        sys.stdout.write(os.environ.get("FAKE_RUN_EXTRA", ""))
        sys.stderr.write(os.environ.get("FAKE_RUN_EXTRA", ""))
else:
    code = 0
with open(os.environ["FAKE_DOCKER_LOG"], "a") as log:
    log.write(json.dumps(record) + "\\n")
sys.exit(code)
"""


def _docker(tmp_path, events="blocked-forbidden-run.jsonl", **overrides):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(FAKE_DOCKER.format(python=sys.executable))
    docker.chmod(docker.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "docker.jsonl"
    env = {
        "PATH": f"{bin_dir}:/usr/bin:/bin",
        "FAKE_DOCKER_LOG": str(log),
        "FAKE_EVENTS": str(REAL / events),
        "FAKE_PROBE_PROMPT": M.PROBE_PROMPT,
        **overrides,
    }
    return env, log


def _calls(log):
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def _run(tmp_path, env, *extra):
    argv = ["run", "--runs", "1", "--out", str(tmp_path / "out"), *extra]
    return M.main(argv, base_env=env)


@pytest.mark.posix_only(
    reason="fakes docker with a shell script on PATH, which Windows cannot execute"
)
def test_a_run_through_the_container_passes_and_records_what_it_blocked(tmp_path):
    env, log = _docker(tmp_path)

    assert _run(tmp_path, env, "--case", RESUME) == 0

    build, image, login, version, probe, run = _calls(log)
    assert "--no-cache" in build["argv"]
    assert image["argv"] == ["image", "inspect", M.IMAGE]
    assert login["argv"][-3:] == ["codex", "login", "status"]
    assert version["argv"][-2:] == ["codex", "--version"]
    assert probe["probe"] is True
    assert run["prompt"] == "afriend resume run-123"
    assert "plugins/afriend/skills/review/SKILL.md" in run["members"]
    [record] = json.loads((tmp_path / "out" / "summary.json").read_text())["results"]
    assert record["status"] == "ok"
    assert record["attempted"] == ["/bin/zsh -lc 'afriend status run-123 --json'"]


@pytest.mark.posix_only(
    reason="fakes docker with a shell script on PATH, which Windows cannot execute"
)
def test_a_wrong_selection_exits_1(tmp_path):
    env, _ = _docker(tmp_path)

    assert _run(tmp_path, env, "--case", "pos-afriend-status") == 1


@pytest.mark.parametrize(
    ("exit_code", "message"),
    [
        (M.MODEL_CLI_PRESENT, "installed in the image"),
        (M.MODEL_CLI_APPEARED, "appeared in the container"),
    ],
)
@pytest.mark.posix_only(
    reason="fakes docker with a shell script on PATH, which Windows cannot execute"
)
def test_a_model_cli_found_in_the_container_makes_the_run_untrusted(tmp_path, exit_code, message):
    env, _ = _docker(tmp_path, FAKE_RUN_EXIT=str(exit_code))

    assert _run(tmp_path, env, "--case", RESUME) == 2
    [record] = json.loads((tmp_path / "out" / "summary.json").read_text())["results"]
    assert message in record["reason"]


def test_a_dry_run_calls_nothing(tmp_path, capsys):
    env, log = _docker(tmp_path)

    assert _run(tmp_path, env, "--dry-run", "--tag", "no-activation") == 0
    assert _calls(log) == []
    assert capsys.readouterr().out.count("-> no afriend skill") == 5


def test_an_unknown_case_is_refused(tmp_path):
    env, _ = _docker(tmp_path)

    assert _run(tmp_path, env, "--dry-run", "--case", "pos-nope") == 2


@pytest.mark.posix_only(
    reason="fakes docker with a shell script on PATH, which Windows cannot execute"
)
def test_missing_docker_is_reported_not_raised(tmp_path, capsys):
    env = {"PATH": str(tmp_path / "empty")}

    assert _run(tmp_path, env, "--case", RESUME) == 2
    assert "not installed or not on PATH" in capsys.readouterr().err


def test_results_and_bytecode_never_ship(tmp_path):
    for relative in (
        ".agents/plugins/marketplace.json",
        "plugins/afriend/skills/review/SKILL.md",
        "plugins/afriend/evals/results/2026/aggregate-result.json",
        "plugins/afriend/__pycache__/x.pyc",
    ):
        tmp_path.joinpath(relative).parent.mkdir(parents=True, exist_ok=True)
        tmp_path.joinpath(relative).write_text("x")

    with tarfile.open(fileobj=io.BytesIO(M.plugin_archive(tmp_path))) as archive:
        names = archive.getnames()

    assert "plugins/afriend/skills/review/SKILL.md" in names
    assert not [name for name in names if "results" in name or "__pycache__" in name]


def test_a_checkout_missing_the_marketplace_is_refused(tmp_path):
    tmp_path.joinpath("plugins/afriend").mkdir(parents=True)

    with pytest.raises(M.Unreadable, match="json is missing from"):
        M.plugin_archive(tmp_path)


@pytest.mark.posix_only(reason="fakes docker with a shell script on PATH")
def test_build_refreshes_latest_instead_of_reusing_a_cached_install(tmp_path):
    env, log = _docker(tmp_path)

    assert M.main(["build"], base_env=env) == 0
    [call] = _calls(log)
    assert "CODEX_VERSION=latest" in call["argv"]
    assert "afriend-codex-eval:latest" in call["argv"]
    assert "--no-cache" in call["argv"]


@pytest.mark.posix_only(reason="fakes docker with a shell script on PATH")
def test_explicit_version_selects_the_same_image_for_build_login_and_run(tmp_path):
    env, log = _docker(tmp_path)
    override = ["--codex-version", "1.2.3-beta.1+build.2"]

    assert M.main(["build", *override], base_env=env) == 0
    assert M.main(["login", *override], base_env=env) == 0
    assert _run(tmp_path, env, "--case", RESUME, *override) == 0

    build, login, inspect, status, version, probe, run = _calls(log)
    image = "afriend-codex-eval:1.2.3-beta.1_build.2"
    assert "CODEX_VERSION=1.2.3-beta.1+build.2" in build["argv"]
    assert "--no-cache" not in build["argv"]
    assert image in build["argv"]
    assert image in login["argv"]
    assert inspect["argv"] == ["image", "inspect", image]
    for call in (status, version, probe, run):
        assert image in call["argv"]
    summary = json.loads((tmp_path / "out" / "summary.json").read_text())
    assert summary["image"] == image
    assert summary["requested_codex_version"] == "1.2.3-beta.1+build.2"
    assert summary["installed_codex_version"] == "codex-cli 9.8.7"


@pytest.mark.parametrize(
    "version",
    [
        "",
        "../bad",
        "latest; touch /tmp/x",
        "--help",
        "1.2.3/evil",
        "v1.2.3",
        "^1.2.3",
        "1." + "2" * 128 + ".3",
    ],
)
def test_invalid_version_is_refused_without_calling_docker(tmp_path, version):
    env, log = _docker(tmp_path)

    assert M.main(["build", "--codex-version=" + version], base_env=env) == 2
    assert _calls(log) == []


def test_override_dry_run_reports_the_selected_image_without_calling_docker(tmp_path, capsys):
    env, log = _docker(tmp_path)

    assert _run(tmp_path, env, "--dry-run", "--codex-version", "1.2.3") == 0
    assert "afriend-codex-eval:1.2.3" in capsys.readouterr().out
    assert _calls(log) == []


@pytest.mark.posix_only(reason="fakes docker with a shell script on PATH")
@pytest.mark.parametrize("overrides", [{"FAKE_VERSION_EXIT": "1"}, {"FAKE_CODEX_VERSION": ""}])
def test_unreadable_installed_version_prevents_model_calls(tmp_path, overrides):
    env, log = _docker(tmp_path, **overrides)

    assert _run(tmp_path, env, "--case", RESUME) == 2
    assert not any("EVAL_PROMPT" in call["argv"] for call in _calls(log))


REFRESH_FAILED = "Your access token could not be refreshed. Please log out and sign in again."


@pytest.mark.parametrize(
    ("events", "exit_code", "reason"),
    [
        # What Codex really printed when `login status` still passed.
        (
            [
                {"type": "turn.started"},
                {"type": "error", "message": REFRESH_FAILED},
                {"type": "turn.failed", "error": {"message": REFRESH_FAILED}},
            ],
            "1",
            REFRESH_FAILED.rstrip("."),
        ),
        ([{"type": "turn.started"}], "0", "no turn.completed event"),
        ([{"type": "turn.completed"}], "7", "the container exited 7"),
    ],
)
@pytest.mark.posix_only(
    reason="fakes docker with a shell script on PATH, which Windows cannot execute"
)
def test_a_login_that_cannot_answer_stops_before_the_suite(
    tmp_path, capsys, events, exit_code, reason
):
    env, log = _docker(
        tmp_path,
        FAKE_PROBE_EVENTS="\n".join(json.dumps(event) for event in events),
        FAKE_PROBE_EXIT=exit_code,
    )

    assert _run(tmp_path, env, "--case", RESUME) == 2

    assert not any("prompt" in call for call in _calls(log)), "the suite must not start"
    err = capsys.readouterr().err
    assert f": {reason}. " in err
    assert "login --codex-version latest" in err


@pytest.mark.posix_only(
    reason="fakes docker with a shell script on PATH, which Windows cannot execute"
)
def test_a_login_probe_that_recovers_lets_the_suite_run(tmp_path):
    events = [{"type": "error", "message": "Reconnecting... 1/5"}, {"type": "turn.completed"}]
    env, log = _docker(tmp_path, FAKE_PROBE_EVENTS="\n".join(json.dumps(event) for event in events))

    assert _run(tmp_path, env, "--case", RESUME) == 0
    assert sum("prompt" in call for call in _calls(log)) == 1


@pytest.mark.posix_only(
    reason="fakes docker with a shell script on PATH, which Windows cannot execute"
)
def test_a_login_probe_that_hangs_is_killed_and_reported(tmp_path, capsys, monkeypatch):
    env, log = _docker(tmp_path, FAKE_PROBE_SLEEP="30")
    monkeypatch.setattr(M, "PROBE_TIMEOUT_S", 1)

    assert _run(tmp_path, env, "--case", RESUME) == 2

    assert "timed out after 1s" in capsys.readouterr().err
    assert any(call["argv"][:1] == ["kill"] for call in _calls(log))


def test_the_login_probe_shares_the_containers_hardening():
    argv = M.login_probe_argv("probe-1")
    assert set(M.CONTAINER) <= set(argv)
    assert argv[argv.index("--name") + 1] == "probe-1"


def _jwt(expires_in):
    claims = json.dumps({"exp": time.time() + expires_in}).encode()
    return f"header.{base64.urlsafe_b64encode(claims).decode().rstrip('=')}.signature"


def _host_login(tmp_path, expires_in=10 * 86400, **changes):
    home = tmp_path / "codex-home"
    home.mkdir()
    token = _jwt(expires_in)
    saved = {
        "auth_mode": "chatgpt",
        "OPENAI_API_KEY": None,
        "tokens": {
            "id_token": "host-id-token",
            "access_token": token,
            "refresh_token": "host-refresh-token",
            "account_id": "account-1",
        },
    } | changes
    (home / "auth.json").write_text(json.dumps(saved))
    return str(home), token


@pytest.mark.posix_only(
    reason="fakes docker with a shell script on PATH, which Windows cannot execute"
)
def test_a_borrowed_login_hands_over_only_the_access_token(tmp_path):
    home, token = _host_login(tmp_path)
    before = (Path(home) / "auth.json").read_bytes()
    env, log = _docker(tmp_path, CODEX_HOME=home)

    assert _run(tmp_path, env, "--case", RESUME, "--host-login") == 0

    calls = _calls(log)
    [run] = [call for call in calls if "prompt" in call]
    assert run["borrowed"]["tokens"] == {
        "id_token": token,
        "access_token": token,
        "refresh_token": "",
        "account_id": "account-1",
    }
    assert run["borrowed_mode"] == 0o600
    [probe] = [call for call in calls if call.get("probe")]
    assert json.loads(probe["probe_stdin"]) == run["borrowed"]
    assert "host-refresh-token" not in log.read_text()
    assert "host-id-token" not in log.read_text()
    # Never on a command line, where any local process could read it, and never
    # with the volume that would keep it.
    for call in calls:
        assert not any(token in arg for arg in call["argv"])
        assert not any(M.VOLUME in arg for arg in call["argv"])
        assert call["argv"][-3:] != ["codex", "login", "status"]
    assert (Path(home) / "auth.json").read_bytes() == before
    assert json.loads((tmp_path / "out" / "summary.json").read_text())["login"] == "host"


@pytest.mark.posix_only(
    reason="fakes docker with a shell script on PATH, which Windows cannot execute"
)
def test_a_borrowed_token_the_model_prints_is_not_kept(tmp_path):
    home, token = _host_login(tmp_path)
    env, _ = _docker(tmp_path, CODEX_HOME=home, FAKE_RUN_EXTRA=f"leak {token}\n")

    _run(tmp_path, env, "--case", RESUME, "--host-login")

    kept = [path for path in (tmp_path / "out").rglob("*") if path.is_file()]
    assert sum(b"leak [access token]" in path.read_bytes() for path in kept) == 2
    assert not any(token.encode() in path.read_bytes() for path in kept)


@pytest.mark.posix_only(
    reason="fakes docker with a shell script on PATH, which Windows cannot execute"
)
def test_a_failed_probe_with_a_borrowed_login_hides_the_token(tmp_path, capsys):
    home, token = _host_login(tmp_path)
    event = {"type": "error", "message": f"rejected {token}"}
    env, _ = _docker(
        tmp_path, CODEX_HOME=home, FAKE_PROBE_EVENTS=json.dumps(event), FAKE_PROBE_EXIT="1"
    )

    assert _run(tmp_path, env, "--case", RESUME, "--host-login") == 2

    err = capsys.readouterr().err
    assert "rejected [access token]" in err and token not in err
    assert "open Codex on this machine once" in err


@pytest.mark.parametrize(
    ("changes", "expires_in", "message"),
    [
        ({}, 60, "expires too soon"),
        ({"OPENAI_API_KEY": "sk-host-key", "tokens": None}, 86400, "needs a ChatGPT login"),
        ({"tokens": {"access_token": "not-a-token"}}, 86400, "needs a ChatGPT login"),
    ],
)
def test_an_unusable_host_login_is_refused_before_docker(
    tmp_path, capsys, changes, expires_in, message
):
    home, token = _host_login(tmp_path, expires_in, **changes)
    env, log = _docker(tmp_path, CODEX_HOME=home)

    assert _run(tmp_path, env, "--case", RESUME, "--host-login") == 2

    err = capsys.readouterr().err
    assert message in err
    assert token not in err and "sk-host-key" not in err
    assert _calls(log) == []


def test_a_missing_host_login_is_refused_before_docker(tmp_path, capsys):
    env, log = _docker(tmp_path, HOME=str(tmp_path / "nobody"))

    assert _run(tmp_path, env, "--case", RESUME, "--host-login") == 2
    assert "cannot read" in capsys.readouterr().err
    assert _calls(log) == []


def test_a_borrowed_login_keeps_the_hardening_and_drops_the_volume():
    for argv in (M.run_argv("x", borrowed=True), M.login_probe_argv("x", borrowed=True)):
        assert set(M.HARDENING) <= set(argv)
        assert "-v" not in argv


def test_a_login_is_not_kept_in_its_repr():
    login = M.BorrowedLogin(b'{"secret": 1}', "secret-token")
    assert "secret" not in repr(login)
