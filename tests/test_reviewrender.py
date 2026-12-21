"""`render_finding_body`, `render_summary` and `render_export`.

The template and summary tests feed hand-built export dictionaries to the
renderers, so each case stays small. `render_export` runs against real
`afriend run` output (scripted fake friends), built once per module.
"""

import json
from pathlib import Path
import re
import shutil

from e2e_helpers import run_af
import pytest

from afriend import reviewrender
from afriend.reviewexport import build_export
from afriend.reviewmarkdown import safe_text
from afriend.reviewrender import (
    SUMMARY_LIMIT,
    _clip,
    render_export,
    render_finding_body,
    render_summary,
)

BODY_START = "**🔴 high · security** · raised by **"


def _finding(**overrides: object) -> dict[str, object]:
    finding: dict[str, object] = {
        "id": "c-0001@1",
        "friends": ["codex · security"],
        "amended_by": [],
        "round": 1,
        "snapshot_index": None,
        "lens": "security",
        "severity": "high",
        "state": "settled-upheld",
        "judges": {"upheld": 2, "refuted": 0, "unproven": 0},
        "resolution": None,
        "advisory": False,
        "title": "Tokens are logged.",
        "path": "src/a.py",
        "line": 34,
        "end_line": None,
        "location_raw": "src/a.py:34",
        "placement": "inline",
        "body_markdown": "",
    }
    finding.update(overrides)
    return finding


def _body(finding: dict[str, object], **kwargs: str) -> str:
    kwargs.setdefault("evidence", "The token is printed.")
    kwargs.setdefault("failure_scenario", "An attacker reads the log.")
    return render_finding_body(finding, **kwargs)


def _friend(label: str, **overrides: object) -> dict[str, object]:
    provider = label.split(" · ")[0]
    friend: dict[str, object] = {
        "label": label,
        "provider": provider,
        "model": "m-1",
        "lens": label.split(" · ")[-1],
        "status": "ok",
        "failed_rounds": [],
        "independent": True,
        "host_family": False,
    }
    friend.update(overrides)
    return friend


def _export(findings: list[dict[str, object]], **overrides: object) -> dict[str, object]:
    export: dict[str, object] = {
        "schema": "afriend.review-export/1",
        "run": "run-20261219T000000-abcd1234",
        "mode": "crossexam",
        "afriend_version": "1.2.3",
        "scope": "repo",
        "snapshot": {"commit": "a" * 40, "base_commit": "b" * 40, "base_dirty": True},
        "snapshots": [{"commit": "a" * 40, "base_commit": "b" * 40, "base_dirty": True}],
        "artifact": "spec.md",
        "counts": {
            "total": len(findings),
            "by_state": {"settled-upheld": len(findings)},
            "by_severity": {"high": len(findings)},
        },
        "friends": [
            _friend("codex · security"),
            _friend("gemini · design"),
            _friend("claude · perf"),
        ],
        "summary_markdown": "",
        "findings": findings,
    }
    export.update(overrides)
    return export


# --- Comment body -------------------------------------------------------------


def test_body_template_is_uniform() -> None:
    first = _body(_finding(), evidence="E1", failure_scenario="F1")
    second = _body(
        _finding(
            id="c-0002@1",
            friends=["gemini · design"],
            title="Another thing.",
            location_raw="b.py",
        ),
        evidence="E2",
        failure_scenario="F2",
    )
    for body in (first, second):
        assert body.startswith(BODY_START)
        assert "**Evidence:** " in body
        assert "**What goes wrong:** " in body
        assert body.endswith("</sub>")
    assert "<sub>afriend `c-0001@1` · " in first
    # The two bodies differ only in the substituted values.
    substitutions = {
        "codex · security": "gemini · design",
        "c-0001@1": "c-0002@1",
        "Tokens are logged.": "Another thing.",
        "E1": "E2",
        "F1": "F2",
        "src/a.py:34": "b.py",
    }
    expected = first
    for old, new in substitutions.items():
        expected = expected.replace(old, new)
    assert expected == second


def test_badges() -> None:
    def badge(**overrides: object) -> str:
        return _body(_finding(**overrides)).split("\n\n")[0]

    assert badge().endswith("✅ upheld by 2/2 judges")
    assert badge(
        state="settled-upheld", judges={"upheld": 2, "refuted": 1, "unproven": 0}
    ).endswith("✅ upheld by 2/3 judges")
    assert badge(state="unproven").endswith("❔ unproven")
    assert badge(state="deadlocked").endswith("⚖️ deadlocked")
    assert badge(state="settled-refuted").endswith("❌ refuted")
    assert badge(state="reported", judges=None).endswith("📝 reported")
    assert badge(state="unassessed", judges=None).endswith("❔ not assessed")
    assert badge(state="reported", judges=None, advisory=True).endswith(
        "📝 reported · *(advisory)*"
    )
    resolved = badge(resolution={"disposition": "accepted-risk", "evidence": "x", "verified": "y"})
    assert resolved.endswith("✅ upheld by 2/2 judges · resolved: accepted-risk")


def test_severity_icons() -> None:
    assert _body(_finding(severity="medium")).startswith("**🟠 medium · ")
    assert _body(_finding(severity="low")).startswith("**🟡 low · ")


def test_host_family_marker_in_body() -> None:
    body = _body(
        _finding(friends=["claude · perf", "codex · security"]), host_family={"claude · perf"}
    )
    assert "raised by **claude · perf †, codex · security**" in body


def test_body_truncates_long_fields() -> None:
    body = _body(_finding(), evidence="e" * 5_000, failure_scenario="f" * 5_000)
    assert body.count("… (truncated; full text in report.md)") == 2
    assert "e" * 4_001 not in body
    assert "e" * 4_000 in body
    short = _body(_finding(), evidence="e" * 4_000)
    assert "truncated" not in short


def test_body_stays_under_github_limit_for_hostile_input() -> None:
    body = _body(
        _finding(title="<" * 5_000, location_raw="<" * 5_000),
        evidence="<@#[" * 5_000,
        failure_scenario="\\" * 10_000,
    )
    assert len(body) < 40_000


def test_rendered_text_is_sanitised() -> None:
    hostile = "@alice <b>x</b> ![i](u) a|b #12 !34 https://example.com/x"
    finding = _finding(title=hostile, location_raw=hostile)
    body = _body(finding, evidence=hostile, failure_scenario=hostile)
    summary = render_summary(
        _export([_finding(title=hostile, location_raw=hostile, body_markdown=body)])
    )
    for text in (body, summary):
        assert "@a" not in text
        assert "<b>" not in text
        assert "![" not in text
        assert not re.search(r"[#!]\d", text)
        assert "(https://example.com/x)" not in text
    table_row = next(line for line in summary.splitlines() if line.startswith("| 🔴"))
    assert "a\\|b" in table_row
    assert len(re.findall(r"(?<!\\)\|", table_row)) == 6


@pytest.mark.parametrize("fence", ["~~~", "```", "~~~python", "  ~~~", "````"])
def test_model_fences_cannot_escape_their_field(fence: str) -> None:
    text = f"first line\n{fence}\nrun this\n# heading\n---\n    indented\n- item"
    body = _body(_finding(), evidence=text, failure_scenario=text)
    lines = body.split("\n")
    # Past the label line, every line of a field is inside a block quote.
    in_field = False
    for line in lines:
        if line.startswith("**Evidence:**") or line.startswith("**What goes wrong:**"):
            in_field = True
            continue
        if line == "":
            in_field = False
            continue
        if in_field:
            assert line.startswith(">"), line
    assert not re.search(r"^[ \t]*(~~~|```)", body, re.MULTILINE)
    assert "\n\n**What goes wrong:** first line" in body
    assert body.endswith("</sub>")
    assert "\n\n<sub>afriend " in body


def test_unclosed_fence_leaves_following_template_outside_any_fence() -> None:
    body = _body(_finding(), evidence="a\n~~~\nb\n```\nc", failure_scenario="d")
    # Walk the quoted lines the way a Markdown parser would: a fence that is
    # still open at the end of a quote closes with the quote.
    for marker in ("**What goes wrong:**", "<sub>afriend"):
        index = body.index(marker)
        before = body[:index]
        assert before.endswith("\n\n"), marker
        last_block = before.rstrip("\n").rsplit("\n\n", 1)[-1]
        assert all(
            line.startswith(("**Evidence:**", "**What goes wrong:**", ">"))
            for line in last_block.split("\n")
        )
        assert not re.search(r"^[ \t]*(~~~|```)", last_block, re.MULTILINE)


def test_empty_fields_say_so() -> None:
    body = _body(_finding(), evidence="", failure_scenario="  \n ")
    assert "**Evidence:** not provided" in body
    assert "**What goes wrong:** not provided" in body


# --- Summary -----------------------------------------------------------------


def test_summary_table_and_footer() -> None:
    findings = [
        _finding(id="c-0001@1", title="First."),
        _finding(
            id="c-0002@1",
            title="Second.",
            severity="medium",
            friends=["codex · security", "gemini · design"],
            state="unproven",
            judges={"upheld": 0, "refuted": 0, "unproven": 2},
            path="src/b.py",
            line=None,
            location_raw="src/b.py",
        ),
        _finding(id="c-0003@1", title="Third.", severity="low", state="deadlocked"),
    ]
    export = _export(
        findings,
        friends=[
            _friend("codex · security", model="gpt-5.5"),
            _friend("gemini · design"),
            _friend("claude · perf", host_family=True),
        ],
    )
    summary = render_summary(export)
    assert summary.startswith("### 🔍 afriend review: crossexam · 3 friends · 3 findings")
    rows = [
        line for line in summary.splitlines() if line.startswith("| ") and "Severity" not in line
    ]
    assert len(rows) == 3
    assert [row.split(" | ")[1] for row in rows] == ["First.", "Second.", "Third."]
    assert "`src/a.py:34`" in rows[0]
    assert "`src/b.py`" in rows[1]
    assert "codex · security, gemini · design" in rows[1]
    assert "✅ upheld by 2/2 judges" in rows[0]
    footer = summary.split("\n---\n", 1)[1]
    assert "`1.2.3`" in footer
    assert "`run-20261219T000000-abcd1234`" in footer
    assert f"`{'a' * 40}`" in footer
    assert "provider `codex`, model `gpt-5.5`" in footer
    assert "claude · perf †: provider `claude`" in footer
    assert "† host-family worker" in footer


def test_summary_singular_counts() -> None:
    export = _export([_finding()], friends=[_friend("codex · security")])
    assert render_summary(export).startswith(
        "### 🔍 afriend review: crossexam · 1 friend · 1 finding\n"
    )


def test_summary_marks_host_family_in_rows() -> None:
    export = _export(
        [_finding(friends=["claude · perf"])],
        friends=[_friend("claude · perf", host_family=True)],
    )
    assert "claude · perf †" in render_summary(export)


def test_summary_details_for_summary_placement() -> None:
    placed = _finding(id="c-0001@1", body_markdown="BODY-PLACED")
    unplaced = _finding(
        id="c-0002@1",
        path=None,
        line=None,
        location_raw="somewhere",
        placement="summary",
        body_markdown="BODY-UNPLACED",
    )
    summary = render_summary(_export([placed, unplaced]))
    assert "BODY-PLACED" not in summary.replace("BODY-UNPLACED", "")
    assert "<details>" in summary
    assert summary.count("<details>") == 1 == summary.count("</details>")
    block = summary[summary.index("<details>") : summary.index("</details>")]
    assert "BODY-UNPLACED" in block
    assert "**Not placed on a line:** 1 finding" in summary
    assert "`somewhere`" in summary


def test_summary_caps_at_60000() -> None:
    big = "x" * 4_000
    findings = [
        _finding(
            id=f"c-{n:04d}@1",
            title=f"Finding {n} " + "t" * 400,
            placement="summary",
            body_markdown=big,
        )
        for n in range(300)
    ]
    summary = render_summary(_export(findings))
    assert len(summary) <= SUMMARY_LIMIT
    assert "<details>" not in summary
    assert "omitted here for length" in summary
    # Details are dropped before rows: every row survives while they fit.
    modest = [
        _finding(id=f"c-{n:04d}@1", title="t", placement="summary", body_markdown="y" * 400)
        for n in range(150)
    ]
    kept = render_summary(_export(modest))
    assert len(kept) <= SUMMARY_LIMIT
    assert kept.count("<details>") == 0 or kept.count("<details>") == 150


def test_summary_cuts_rows_when_the_table_alone_is_too_long() -> None:
    findings = [
        _finding(id=f"c-{n:04d}@1", title="t" * 400, friends=["codex · security"] * 40)
        for n in range(300)
    ]
    summary = render_summary(_export(findings))
    assert len(summary) <= SUMMARY_LIMIT
    rows = [
        line for line in summary.splitlines() if line.startswith("| ") and "Severity" not in line
    ]
    omitted = 300 - len(rows)
    assert 0 < omitted < 300
    assert f"… and {omitted} more findings (see report.md)" in summary
    # The footer survives the cut.
    assert "**Run details**" in summary


def test_summary_names_failed_friends_when_nothing_found() -> None:
    export = _export(
        [],
        friends=[
            _friend("codex · security", status="failed", failed_rounds=[1, 2]),
            _friend("gemini · design", status="skipped"),
            _friend("claude · perf"),
        ],
    )
    summary = render_summary(export)
    assert summary.startswith("### 🔍 afriend review: crossexam · 3 friends · 0 findings")
    assert "No findings from 3 friends." in summary
    assert "not a clean review" in summary
    assert "codex · security failed (round 1, 2)" in summary
    assert "gemini · design did not run" in summary
    assert "claude · perf failed" not in summary
    assert (
        "codex · security: provider `codex`, model `m-1`, reported model not recorded, "
        "**failed** in round 1, 2"
    ) in summary
    assert "|" not in summary.split("**Run details**")[0]


def test_summary_and_body_name_the_model_each_cli_reported() -> None:
    friend = _friend("pi · spec") | {"reported_models": ["kimi-k3-1-pro"]}
    silent = _friend("opencode · ops") | {"reported_models": []}
    summary = render_summary(_export([], friends=[friend, silent]))
    assert "pi · spec: provider `pi`, model `m-1`, reported `kimi-k3-1-pro`" in summary
    assert "opencode · ops: provider `opencode`, model `m-1`, no model reported" in summary
    body = render_finding_body(
        {"friends": ["pi · spec"], "friend_models": {"pi · spec": ["kimi-k3-1-pro"]}},
        evidence="e",
        failure_scenario="f",
    )
    assert "raised by **pi · spec (kimi-k3-1-pro)**" in body


def test_summary_without_failures_is_not_alarming() -> None:
    summary = render_summary(_export([]))
    assert "No findings from 3 friends." in summary
    assert "Incomplete" not in summary
    assert "not a clean review" not in summary


def test_summary_lists_downgrades_and_non_independent_friends() -> None:
    export = _export([_finding()], friends=[_friend("codex · security", independent=False)])
    summary = render_summary(export, downgrades=["codex is the host @bob", "x"])
    assert "not independent (advisory)" in summary
    assert "- Downgrade: codex is the host @" in summary
    assert "@bob" not in summary


def test_summary_counts_line() -> None:
    export = _export(
        [_finding()],
        counts={
            "total": 3,
            "by_state": {"settled-upheld": 1, "unproven": 1, "discarded": 1},
            "by_severity": {"high": 3},
        },
    )
    assert (
        "**Findings by state:** 1 upheld · 1 unproven · 1 discarded (not listed)"
        in render_summary(export)
    )


# --- render_export against real runs -------------------------------------------

pytestmark_e2e = pytest.mark.e2e


def _artifact(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "spec.md"
    path.write_text("# spec\n\nA design with problems.\n")
    return path


def _only_run(base: Path) -> Path:
    runs = sorted((base / "runs").iterdir())
    assert len(runs) == 1, runs
    return runs[0].resolve()


@pytest.fixture(scope="module")
def report_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("render-report")
    result = run_af(base, _artifact(base), "--friend", "fake:good", "--friend", "fake:severity_mix")
    assert result.returncode == 0, result.stderr
    return _only_run(base)


@pytest.fixture(scope="module")
def crossexam_run(tmp_path_factory: pytest.TempPathFactory) -> Path:
    base = tmp_path_factory.mktemp("render-crossexam")
    friends = ["--friend", "fake:judge_uphold_a", "--friend", "fake:judge_refute"]
    result = run_af(
        base, _artifact(base), *friends, "--friend", "fake:judge_uphold_b", mode="crossexam"
    )
    assert result.returncode == 0, result.stderr
    return _only_run(base)


def _ledger_claims(run_dir: Path) -> dict[str, dict]:
    records = [
        json.loads(line)
        for line in (run_dir / "claims.jsonl").read_text().splitlines()
        if line.strip()
    ]
    return {r["id"]: r for r in records if r.get("type") == "claim" or "failure_scenario" in r}


@pytest.mark.e2e
@pytest.mark.parametrize("fixture", ["report_run", "crossexam_run"])
def test_render_export_fills_every_body_from_the_claim(
    fixture: str, request: pytest.FixtureRequest
) -> None:
    run_dir: Path = request.getfixturevalue(fixture)
    export = render_export(run_dir, root=run_dir.parent)
    plain = build_export(run_dir, root=run_dir.parent)
    findings = export["findings"]
    assert isinstance(findings, list) and findings
    claims = _ledger_claims(run_dir)
    for finding, bare in zip(findings, plain["findings"], strict=True):  # type: ignore[arg-type]
        body = finding["body_markdown"]
        assert body.startswith("**"), body
        assert "**Evidence:** " in body and "**What goes wrong:** " in body
        assert body.endswith("</sub>")
        claim = claims[finding["id"]]
        assert claim["failure_scenario"].split("\n")[0].strip()[:20] in body
        # The export schema itself is unchanged: bodies fill in, nothing is added.
        assert set(finding) == set(bare)
        assert {k: v for k, v in finding.items() if k != "body_markdown"} == {
            k: v for k, v in bare.items() if k != "body_markdown"
        }
    summary = export["summary_markdown"]
    assert isinstance(summary, str) and summary.startswith("### 🔍 afriend review: ")
    assert len(summary) <= SUMMARY_LIMIT
    assert f"`{export['run']}`" in summary


@pytest.mark.e2e
def test_render_export_neutralises_hostile_claim_text(report_run: Path, tmp_path: Path) -> None:
    target = tmp_path / "copied" / report_run.name
    shutil.copytree(report_run, target, symlinks=True)
    lines = []
    for line in (target / "claims.jsonl").read_text().splitlines():
        record = json.loads(line)
        if "failure_scenario" in record:
            record["evidence"] = "@alice <b>x</b> ![i](u)\n~~~\nunclosed"
            record["failure_scenario"] = "boom\n```\nnever closed"
        lines.append(json.dumps(record))
    (target / "claims.jsonl").write_text("\n".join(lines) + "\n")
    export = render_export(target.resolve(), root=target.parent.resolve())
    for finding in export["findings"]:  # type: ignore[attr-defined]
        body = finding["body_markdown"]
        assert "@alice" not in body and "<b>" not in body and "![" not in body
        assert "\n\n**What goes wrong:** boom\n> " in body
        assert not re.search(r"^[ \t]*(~~~|```)", body, re.MULTILINE)


@pytest.mark.e2e
def test_render_export_does_not_write_the_run_directory(report_run: Path) -> None:
    before = {p: p.stat().st_mtime_ns for p in report_run.rglob("*")}
    render_export(report_run, root=report_run.parent)
    assert {p: p.stat().st_mtime_ns for p in report_run.rglob("*")} == before


# --- Many friends keep the summary under the cap -------------------------------


def _failed_friends(count: int) -> list[dict[str, object]]:
    return [
        _friend(f"provider{n} · {'lens' * 40}", status="failed", failed_rounds=list(range(1, 30)))
        for n in range(count)
    ]


@pytest.mark.parametrize("count", [60, 400, 2_000])
def test_summary_with_many_failed_friends_stays_under_the_cap(count: int) -> None:
    summary = render_summary(_export([], friends=_failed_friends(count)))
    assert len(summary) <= SUMMARY_LIMIT
    assert f"{count} of {count} friends failed" in summary
    assert f"{count} friends · 0 findings" in summary
    assert "not a clean review" in summary
    assert "**Run details**" in summary
    assert "… and " in summary and "more (see report.md)" in summary


def test_summary_with_many_findings_and_many_failed_friends_stays_under_the_cap() -> None:
    many = [f"provider{n} · {'lens' * 40}" for n in range(400)]
    findings = [
        _finding(
            id=f"c-{n:04d}@1",
            title="t" * 400,
            friends=many,
            placement="summary",
            body_markdown="z" * 4_000,
        )
        for n in range(300)
    ]
    export = _export(findings, friends=_failed_friends(400))
    summary = render_summary(export, downgrades=["d" * 1_000] * 100)
    assert len(summary) <= SUMMARY_LIMIT
    assert "400 of 400 friends failed" in summary
    assert "400 friends · 300 findings" in summary
    assert "**Run details**" in summary


def test_footer_counts_failed_friends_it_does_not_list() -> None:
    summary = render_summary(_export([_finding()], friends=_failed_friends(80)))
    assert "- … and 30 more friends (30 failed or did not run)" in summary


def test_body_names_are_capped() -> None:
    body = _body(_finding(friends=[f"p{n} · lens" for n in range(100)]))
    assert "… and 80 more" in body
    assert len(body) < 5_000


# --- The limits hold on the escaped text ---------------------------------------

HOSTILE = ["<", "@a `x` |", "&1 #2 !3 ~x %y [z] \\ https://example.com/aaa"]


def _outside_code(text: str) -> str:
    """The text with code spans (where raw characters are inert) removed."""
    return re.sub(r"`[^`]*`", "", text.replace("\\`", ""))


def _entities_intact(text: str) -> bool:
    return not re.search(r"&(?!lt;|gt;)", _outside_code(text).replace("&\u200d", ""))


@pytest.mark.parametrize("unit", HOSTILE)
def test_clip_never_splits_a_token(unit: str) -> None:
    escaped = safe_text((unit + " ") * 40)
    for limit in range(len(escaped) + 1):
        clipped = _clip(escaped, limit)
        assert len(clipped) <= limit
        assert escaped.startswith(clipped)
        assert _entities_intact(clipped), clipped
        trailing = len(clipped) - len(clipped.rstrip("\\"))
        assert trailing % 2 == 0, clipped
        assert not re.search(r"[@#!&~%]\Z", clipped) or escaped[len(clipped)] != "\u200d"
        assert "`" not in _outside_code(clipped)  # no code span left open


@pytest.mark.parametrize("unit", HOSTILE)
def test_summary_with_hostile_labels_and_downgrades_stays_under_the_cap(unit: str) -> None:
    label = unit * 200
    friends = [
        _friend(
            f"{label}{n}", status="failed", failed_rounds=[1], provider=unit * 50, model=unit * 50
        )
        for n in range(400)
    ]
    summary = render_summary(_export([], friends=friends), downgrades=[unit * 400] * 100)
    assert len(summary) <= SUMMARY_LIMIT
    assert "400 of 400 friends failed" in summary
    assert "**Run details**" in summary
    assert "400 friends · 0 findings" in summary
    assert "<" not in _outside_code(summary)
    assert _entities_intact(summary)
    assert not re.search(r"@(?=[A-Za-z0-9_])", _outside_code(summary))
    assert not re.search(r"[#!]\d", _outside_code(summary))


def test_hostile_findings_and_friends_together_stay_under_the_cap() -> None:
    friends = _failed_friends(400)
    findings = [
        _finding(
            id=f"c-{n:04d}@1",
            title="<" * 400,
            friends=["<" * 300] * 30,
            placement="summary",
            body_markdown="<" * 4_000,
        )
        for n in range(300)
    ]
    summary = render_summary(_export(findings, friends=friends), downgrades=["<" * 300] * 50)
    assert len(summary) <= SUMMARY_LIMIT
    assert _entities_intact(summary)


def test_body_fields_are_capped_after_escaping() -> None:
    body = _body(_finding(), evidence="<" * 4_000, failure_scenario="@a\n" * 4_000)
    evidence = body.split("\n\n")[2]
    assert len(evidence) <= len("**Evidence:** ") + 4_000 + len(reviewrender.TRUNCATION_NOTE)
    assert "&lt;" * 1_000 in evidence
    assert _entities_intact(body)
    assert not re.search(r"@(?=[A-Za-z0-9_])", _outside_code(body))
    assert evidence.endswith(reviewrender.TRUNCATION_NOTE)
    assert len(body) < 20_000


def test_final_guard_holds_the_limit_and_keeps_head_and_footer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(reviewrender, "SUMMARY_LIMIT", 4_000)
    export = _export([_finding()], friends=_failed_friends(30))
    summary = render_summary(export, downgrades=["note"] * 20)
    assert len(summary) <= 4_000
    assert summary.startswith("### 🔍 afriend review: crossexam · 30 friends · 1 finding")
    assert "30 of 30 friends failed" in summary
    assert "**Findings by state:**" in summary
    assert "**Run details**" in summary
    assert "- afriend `1.2.3`, run `run-20261219T000000-abcd1234`" in summary
    assert summary.endswith(reviewrender._FOOTER_CUT_NOTE)


def test_final_guard_cuts_whole_lines_when_the_head_alone_is_too_long(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(reviewrender, "SUMMARY_LIMIT", 600)
    summary = render_summary(_export([_finding()], friends=_failed_friends(30)))
    assert len(summary) <= 600
    assert summary.startswith("### 🔍 afriend review: crossexam · 30 friends · 1 finding")
    assert summary.endswith(reviewrender.SUMMARY_TRUNCATION_NOTE)
