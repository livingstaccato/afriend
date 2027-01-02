import json
from pathlib import Path
import re
import subprocess
import sys

REPO = Path(__file__).resolve().parents[1]
ASSETS = REPO / "src" / "afriend" / "assets"
ENTRYPOINTS = ASSETS / "entrypoints"
SKILL_NAMES = {"review", "status", "configure", "resolve", "chat"}
PLUGIN_SKILLS = REPO / "plugins" / "afriend" / "skills"


def frontmatter(text: str) -> dict[str, str]:
    assert text.startswith("---\n")
    block = text.split("---\n", 2)[1]
    return {
        key.strip(): value.strip()
        for line in block.splitlines()
        if ":" in line
        for key, _, value in (line.partition(":"),)
    }


def test_entrypoints_are_the_complete_selectable_skill_set():
    from afriend.pluginpayload import SKILL_NAMES as managed_names

    found = {path.name for path in ENTRYPOINTS.iterdir() if (path / "SKILL.md").is_file()}
    assert found == SKILL_NAMES
    assert set(managed_names) == found


def test_all_entrypoints_have_distinct_portable_metadata():
    descriptions = set()
    for name in SKILL_NAMES:
        meta = frontmatter((ENTRYPOINTS / name / "SKILL.md").read_text())
        assert meta["name"] == name
        assert len(meta["description"]) > 40
        descriptions.add(meta["description"])
    assert len(descriptions) == len(SKILL_NAMES)


def test_selectable_skills_present_the_afriend_family_in_codex_ui():
    expected_labels = {
        "review": "afriend review",
        "status": "afriend status",
        "configure": "afriend configure",
        "resolve": "afriend resolve",
        "chat": "afriend chat",
    }
    for name, label in expected_labels.items():
        ui = (ENTRYPOINTS / name / "agents" / "openai.yaml").read_text()
        assert f'display_name: "{label}"' in ui
        assert f'default_prompt: "Use {label}' in ui


def test_review_is_the_primary_entry_with_the_narrow_afriend_triggers():
    text = (ENTRYPOINTS / "review" / "SKILL.md").read_text()
    description = " ".join(frontmatter(text)["description"].lower().split())
    body = " ".join(text.lower().replace("`", "").split())

    assert "/afriend" in text
    for trigger in (
        "explicit afriend",
        "ask/use a friend",
        "directly selects",
    ):
        assert trigger in description, trigger
    for operation in SKILL_NAMES:
        assert operation in body
    assert "afriend run" in body
    assert "afriend resume" in body
    assert "afriend run --resume" in body
    assert "not new executable aliases" in body
    assert "cli command names remain status, doctor, and run" in body
    for generic_request in ("review this", "poke holes", "second opinion"):
        assert generic_request in body
    assert "friend sent me this" in body


def test_activation_descriptions_disclaim_false_triggers_and_resume_handoff():
    review_desc = " ".join(
        frontmatter((ENTRYPOINTS / "review" / "SKILL.md").read_text())["description"]
        .lower()
        .split()
    )
    status_desc = " ".join(
        frontmatter((ENTRYPOINTS / "status" / "SKILL.md").read_text())["description"]
        .lower()
        .split()
    )
    review_ui = (ENTRYPOINTS / "review" / "agents" / "openai.yaml").read_text().lower()
    status_ui = (ENTRYPOINTS / "status" / "agents" / "openai.yaml").read_text().lower()
    configure_ui = (ENTRYPOINTS / "configure" / "agents" / "openai.yaml").read_text().lower()

    assert "a friend sent me this" in review_desc
    assert "second opinion on a review" in review_desc
    assert "resume" in review_ui
    assert "second opinions" in review_ui
    assert "human friend sent" in review_ui
    assert 'never use for "afriend resume' in status_desc
    assert "not afriend resume" in status_ui
    assert "not running a review" in configure_ui


def test_review_names_the_flag_for_every_roster_widening_it_offers():
    """A thin roster must not read as a settled fact.

    The skill already told the host to "offer only feasible choices" when a
    judging roster has one qualifying worker, but named none of the flags that
    perform them -- `--fresh-host-worker` appeared only in references/modes.md,
    and `--enable-provider` nowhere. A reader who obeyed the instruction still
    could not execute the option it told them to offer, so the cheapest
    compliant path was to accept whatever `doctor` happened to report ready.
    An option offered without its flag is not an offer.
    """
    text = (ENTRYPOINTS / "review" / "SKILL.md").read_text()
    body = " ".join(text.lower().split())

    for flag in (
        "--fresh-host-worker",
        "--include-self",
        "--enable-provider",
        "--qualification-policy distinct-sessions",
    ):
        assert flag in body, flag

    # doctor's readiness must be stated as non-authoritative over the roster.
    for phrase in (
        "reports effective readiness, not the roster you are allowed to build",
        "excluded **by default**, not by policy",
        "these flags live on `afriend run`, not",
        "do not conclude a roster is thin from `doctor` alone",
    ):
        assert phrase.lower() in body, phrase

    # The harness must be told it is never the independent reviewer.
    for phrase in (
        "the current harness -- you -- never qualifies",
        "must be reported as self-review",
    ):
        assert phrase in body, phrase


def test_the_thin_roster_gate_precedes_the_dispatch_preflight():
    """Placement is the whole fix.

    The one-qualifying-worker rule lived ~100 lines below the sections that
    tell you how to run, so a top-down reader dispatched before reaching it.
    The gate has to come before the "About to start afriend" block.
    """
    text = (ENTRYPOINTS / "review" / "SKILL.md").read_text()
    gate = text.index("A thin roster is a question for the user")
    dispatch = text.index("About to start afriend")
    running = text.index("## Running it")
    assert gate < dispatch < running, (gate, dispatch, running)


def test_review_sets_session_expectations_before_dispatch_and_after_completion():
    text = (ENTRYPOINTS / "review" / "SKILL.md").read_text()
    lowered = " ".join(text.lower().split())
    assert "about to start afriend" in lowered
    assert "first review request in a host task" in lowered
    assert "new loop iteration" in lowered
    assert "when each friend finishes" in lowered
    assert "task-only" in lowered


def test_review_context_skills_keep_host_resolution_bounded_and_explicit():
    review = " ".join((ENTRYPOINTS / "review" / "SKILL.md").read_text().lower().split())
    router = review  # the router's guidance now lives in review
    configure = " ".join((ENTRYPOINTS / "configure" / "SKILL.md").read_text().lower().split())

    for phrase in (
        "explicit supplied artifact is authoritative",
        "host-visible explicit evidence",
        "selected session window",
        "automatic combining is enabled",
        "default ambiguity policy is ask",
        "same-repository candidates",
        "announce the selection",
        "explicit source choice",
        "never invent a path",
        "does not read cli session history",
    ):
        assert phrase in review, phrase

    for phrase in (
        "all selected plan, review, and change members",
        "cancel, changes only, review only, plan only",
        "change the profile or mode",
        "afriend context compose",
        "afriend run <composite> --repo <root>",
    ):
        assert phrase in router, phrase

    for phrase in (
        "afriend context show",
        "afriend context set",
        "current-task",
        "recent-session",
        "automatic_combine",
        "does not grant",
    ):
        assert phrase in configure, phrase


def test_focused_skills_hold_their_operational_boundaries():
    review = " ".join((ENTRYPOINTS / "review" / "SKILL.md").read_text().lower().split())
    status = " ".join((ENTRYPOINTS / "status" / "SKILL.md").read_text().lower().split())
    configure = " ".join((ENTRYPOINTS / "configure" / "SKILL.md").read_text().lower().split())
    resolve = " ".join((ENTRYPOINTS / "resolve" / "SKILL.md").read_text().lower().split())

    for phrase in ("afriend run", "report", "downgrade", "refusal", "failed", "incomplete"):
        assert phrase in review, phrase
    for phrase in ("afriend doctor", "named run", "never dispatch", "never change"):
        assert phrase in status, phrase
    for phrase in ("persistent", "per-run", "external-tool authority", "exact user-requested"):
        assert phrase in configure, phrase
    for phrase in ("named run", "user-supplied disposition", "evidence", "never invent"):
        assert phrase in resolve, phrase
    assert "afriend run --resume" in resolve
    assert "does not require a disposition or evidence" in resolve


def test_focused_skills_route_the_new_user_workflows_to_stable_cli_commands():
    status = " ".join((ENTRYPOINTS / "status" / "SKILL.md").read_text().lower().split())
    configure = " ".join((ENTRYPOINTS / "configure" / "SKILL.md").read_text().lower().split())
    resolve = " ".join((ENTRYPOINTS / "resolve" / "SKILL.md").read_text().lower().split())

    assert "afriend status <run-id-or-path>" in status
    assert "--watch" in status
    assert "afriend profiles" in configure
    assert "afriend init --guided" in configure
    assert "cannot encode" in configure
    assert "afriend resolve <run-id> --list" in resolve
    assert "afriend resolve <run-id> --next" in resolve


def test_status_and_resolve_explain_how_to_inspect_a_named_run():
    status = " ".join((ENTRYPOINTS / "status" / "SKILL.md").read_text().lower().split())
    resolve = " ".join((ENTRYPOINTS / "resolve" / "SKILL.md").read_text().lower().split())

    for phrase in (
        "${xdg_state_home:-~/.local/state}/afriend/runs/<run-id>",
        "--out",
        "run.json",
        "claims.jsonl",
    ):
        assert phrase in status, ("status", phrase)
    assert "report.md" not in status
    assert "or reads a report as lifecycle evidence" in status

    for phrase in (
        "${xdg_state_home:-~/.local/state}/afriend/runs/<run-id>",
        "--out",
        "report.md",
        "run.json",
        "claims.jsonl",
    ):
        assert phrase in resolve, ("resolve", phrase)
    assert "doctor is readiness only" in status
    assert "per-friend completion/failure" in status
    assert "c-0001@1" in resolve


def test_afriend_references_are_colocated_and_old_source_paths_are_absent():
    router = ENTRYPOINTS / "review"
    for name in ("references/modes.md", "references/ledger.md", "references/troubleshooting.md"):
        assert (router / name).is_file()
    assert not (ASSETS / "SKILL.md").exists()
    assert not (ASSETS / "references").exists()


def test_runtime_assets_project_byte_for_byte_below_the_review_skill():
    for dirname in ("adapters", "harnesses", "lenses"):
        source = ASSETS / dirname
        for path in source.rglob("*"):
            if path.is_file() and path.name != "__init__.py":
                projected = PLUGIN_SKILLS / "review" / dirname / path.relative_to(source)
                assert projected.read_bytes() == path.read_bytes(), projected


def test_plugin_skills_are_the_complete_projection_and_old_skill_is_absent():
    found = {path.name for path in PLUGIN_SKILLS.iterdir() if (path / "SKILL.md").is_file()}
    assert found == SKILL_NAMES
    assert not (PLUGIN_SKILLS / "adversarial-friends").exists()


def test_every_lens_file_has_frontmatter():
    lenses = list((ASSETS / "lenses").glob("*.md"))
    assert len(lenses) >= 6
    for lens in lenses:
        text = lens.read_text()
        assert text.startswith("---\n"), lens
        assert "requires_failure_scenario:" in text, lens


def test_afriend_console_script_is_installed_and_runs():
    # pip/setuptools generate a native `.exe` launcher on Windows rather
    # than a bare `afriend` file -- named explicitly since this test's
    # whole point is exercising the real installed entry point.
    af = Path(sys.executable).parent / ("afriend.exe" if sys.platform == "win32" else "afriend")
    result = subprocess.run([str(af), "--help"], capture_output=True, text=True)
    assert result.returncode == 0
    assert "afriend" in result.stdout


def test_lens_filenames_match_roster_expectations():
    from afriend import cli as af_cli

    names = {p.stem for p in (ASSETS / "lenses").glob("*.md")}
    assert names == set(af_cli.available_lenses())
    assert names >= {"assumptions", "security", "ops", "scope", "testability", "spec-vs-reality"}


def test_scope_lens_is_the_only_advisory_lens():
    for lens in (ASSETS / "lenses").glob("*.md"):
        meta = frontmatter(lens.read_text())
        assert meta["requires_failure_scenario"] == ("false" if lens.stem == "scope" else "true")


def test_skill_frontmatter_values_are_strict_yaml_scalars():
    """Kimi Code parses SKILL.md frontmatter with a strict YAML parser and
    skipped `review` and `status` outright ("bad indentation of a mapping
    entry") because their plain-scalar descriptions contain ": ", which YAML
    reads as a nested mapping. Claude Code and Codex tolerate it, so nothing
    else noticed. A value containing ": " or " #" must be quoted."""
    for root in (ENTRYPOINTS, PLUGIN_SKILLS):
        for name in SKILL_NAMES:
            block = (root / name / "SKILL.md").read_text().split("---\n", 2)[1]
            for line in block.splitlines():
                key, _, value = line.partition(": ")
                value = value.strip()
                if value[:1] == "'":
                    # Single-quoted: '' is the only escape, so the inside
                    # with '' removed must hold no lone quote.
                    inner = value[1:-1]
                    assert len(value) >= 2 and value[-1] == "'", f"{root}/{name}: bad {key}"
                    assert "'" not in inner.replace("''", ""), f"{root}/{name}: bad {key}"
                    continue
                if value[:1] == '"':
                    # Double-quoted YAML escapes are a superset of JSON's for
                    # what a description uses; JSON parsing rejects the rest.
                    json.loads(value)
                    continue
                assert ": " not in value and " #" not in value, (
                    f"{root}/{name}/SKILL.md: unquoted {key!r} is not a valid YAML plain scalar"
                )


# Antigravity loads only this much of a skill's body and drops the rest
# without telling the agent (`agy plugin validate`, agy 1.6.1).
_SKILL_BODY_BYTES = 24_000


def test_every_skill_fits_what_the_strictest_host_loads():
    for name in SKILL_NAMES:
        raw = (ENTRYPOINTS / name / "SKILL.md").read_bytes()
        body = raw.split(b"---\n", 2)[2]
        assert len(body) < _SKILL_BODY_BYTES, (name, len(body))


def test_every_reference_the_review_skill_names_exists_and_is_reachable():
    review = ENTRYPOINTS / "review"
    text = (review / "SKILL.md").read_text()
    named = set(re.findall(r"references/([a-z-]+\.md)", text))
    assert named == {path.name for path in (review / "references").glob("*.md")}
    headings = {
        path.name: {
            re.sub(r"[^a-z0-9 -]", "", line.lstrip("# ").lower()).replace(" ", "-")
            for line in path.read_text().splitlines()
            if line.startswith("#")
        }
        for path in (review / "references").glob("*.md")
    }
    for path in (review / "SKILL.md", *(review / "references").glob("*.md")):
        for target, anchor in re.findall(
            r"\((?:references/)?([a-z-]+\.md)#([a-z0-9-]+)\)", path.read_text()
        ):
            assert anchor in headings[target], (path.name, target, anchor)
