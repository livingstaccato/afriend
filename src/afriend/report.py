"""Render report.md.

The report opens with the outcome and any completeness or gate warning, puts
cross-examination and findings first so a reader sees what was found right
away, and follows with run provenance: the friends table (requested model,
selection source, effort, confinement, status), output guarantees, token usage
and budgets, qualification, downgrades, repository snapshot, external tool
authority, and workspace assets. Without that provenance, a weak critique from
a friend that silently ran at default effort reads as a signal about the
artifact when it is really a signal about the flag matrix -- and a run where
several friends failed would otherwise read as a clean bill of health. Every
friend is listed, including failures, and the empty-findings case says
explicitly that it is not the same as "no problems found."

`render` is a pure function: it only reads its arguments and returns a
string. It never writes files, never mutates `claims`/`aliases`/`run_meta`,
and never calls anything external.

`claim`, `evidence`, `failure_scenario`, and `suggested_fix` are untrusted
prose straight from an adversarial friend's stdout, as are `downgrades`
notes. A line in any of those fields that happens to start with a Markdown
block construct -- an ATX heading (`#`), a fence (backtick run or `~~~`), a
blockquote (`>`), a list marker (`-`/`+`/`*`/`1.`), or a table pipe (`|`) --
is otherwise interpreted as real document structure once concatenated into
report.md. A claim whose text opens with `### c-9999@1 -- critical` renders
as a second, fabricated finding indistinguishable from a real one; a claim
whose evidence contains an unterminated code fence swallows every
subsequent line of the document -- every following claim -- into one inert
code block. `_escape_block` neutralizes exactly the leading marker on each
line so these fields still render as prose, without collapsing newlines or
wrapping the field in a code block of its own.
"""

from collections import Counter
from typing import Any, Final
import unicodedata

from . import egresshint, guarantees, netpolicy, reportedmodel, stopadvice, tokenbudget
from .adapters import _friend_key_values
from .errors import UsageError
from .ledger import Alias, Claim, Verdict
from .modeldisplay import MODEL_SOURCE_LABELS, PROVIDER_DISPLAY_NAMES
from .reportescape import (
    _code_span,
    _escape_block,
    _escape_cell,
    _sanitize_display,
)
from .reviewcompleteness import from_friends
from .reviewstate import ReviewState
from .snapshots import SnapshotIdentity
from .usage import summarize as summarize_usage, unavailable_reason
from .verdicts import CONTESTED, DEADLOCKED, INCOMPLETE, UNPROVEN

SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}
_MODEL_SOURCE_LABELS = MODEL_SOURCE_LABELS
_PROVIDER_DISPLAY_NAMES = PROVIDER_DISPLAY_NAMES

# The states where a reader has to see the argument rather than a label.
# `deadlocked` is the one that must show "both sides quoted
# verbatim", but the same applies to a claim still contested when the run
# stopped and to one no judge could verify: in all three the tool has
# declined to decide, and hiding the reasoning behind a one-word state would
# make that look like a decision.
_NEEDS_BOTH_SIDES = frozenset({DEADLOCKED, CONTESTED, UNPROVEN, INCOMPLETE})


# A line-initial (up to 3 spaces of indentation) Markdown block construct:
# ATX heading, blockquote, bullet/thematic-break marker, table pipe, a
# backtick run (fence or inline span), a tilde fence, an ordered-list
# marker, a Setext H1 underline, or an HTML block start. Bullet/ordered-list
# markers require a trailing space/EOL per CommonMark (so inline uses like
# "*emphasis*", "-5 is negative", or "1.5" are left alone), but a run of 2+
# of the same -/+/* character followed by space/EOL is matched too, since a
# bare line of "---" or "***" is a thematic break (or, under the previous
# line, a Setext heading underline) even with no space after it -- the
# single-marker-plus-space check alone would miss that.
#
# "=" runs: a line consisting of nothing but "=" characters (plus optional
# trailing whitespace) is a Setext H1 underline -- it turns the PRECEDING
# line into a heading, with no leading marker of its own on the underline
# line itself. Per CommonMark this only counts when the entire rest of the
# line is blank, hence the lookahead (unlike "---", "===" has no other
# meaning to preserve, e.g. as a horizontal rule, so this is Setext-only).
#
# "<": CommonMark opens an HTML block on a line-initial "<" (a tag, a
# processing instruction, a declaration, or a comment opener) with no
# "space after the marker" requirement at all -- unescaped, a raw HTML
# block reads straight through to `cmark` (or GitHub's renderer) untouched.
# This single alternative also covers "<!--": an HTML comment block that
# terminates at "-->", not at the next blank line or heading, so left
# unescaped it can swallow every following claim into one inert (and,
# worse, literally invisible -- comments don't render at all) span.
# Reproduced directly: an `evidence` field starting with "<!--" and never
# closing ate 3 of 3 findings under `cmark`.
def _model_source_label(friend: dict[str, Any]) -> str:
    """Render selection provenance without inventing it for older rows."""
    source = friend.get("model_source")
    if isinstance(source, str):
        return _MODEL_SOURCE_LABELS.get(source, "recorded model; selection source unavailable")
    return "recorded model; selection source unavailable"


def _codex_user_config_may_apply(run_meta: dict[str, Any]) -> bool:
    """Whether the persisted authority could have omitted Codex's denial argv."""
    policy = run_meta.get("external_tool_policy")
    if policy == "deny":
        return False
    if policy == "allow":
        return True
    if policy == "scoped-allow":
        grants = run_meta.get("external_tool_grants")
        return not isinstance(grants, list) or "codex" in grants or "*" in grants
    # Metadata that records no policy cannot prove --ignore-user-config.
    return True


def _model_display(friend: dict[str, Any], run_meta: dict[str, Any]) -> object:
    """Do not turn an absent model record into a claim of inheritance."""
    model = friend.get("model")
    if model:
        return model
    if friend.get("model_source") == "cli-default":
        cli = friend.get("cli")
        if isinstance(cli, str) and cli:
            if cli == "codex" and _codex_user_config_may_apply(run_meta):
                return (
                    "Codex CLI selection (no --model passed; user configuration may apply; "
                    "exact model not verified)"
                )
            provider = _PROVIDER_DISPLAY_NAMES.get(cli, cli.title())
            return f"{provider} CLI default (no --model passed; exact model not verified)"
        return "CLI default (no --model passed; exact model not verified)"
    return "recorded model unavailable"


def _external_authority_lines(run_meta: dict[str, Any]) -> list[str]:
    policy = run_meta.get("external_tool_policy")
    if policy == "deny":
        status = "denied"
        detail = "Provider-managed tools and connectors were denied for this run."
    elif policy == "allow":
        status = "explicitly-allowed"
        detail = (
            "Provider-managed tools and connectors were explicitly allowed for this run; "
            "the provider may have inherited integrations not inventoried here."
        )
    elif policy == "scoped-allow":
        status = "scoped-allow"
        grants = run_meta.get("external_tool_grants", [])
        sources = run_meta.get("external_tool_grant_sources")
        sources = sources if isinstance(sources, dict) else {}
        rendered_grants = (
            ", ".join(
                _escape_cell(str(name))
                + (f" ({_escape_cell(str(sources[name]))})" if name in sources else "")
                for name in grants
            )
            if isinstance(grants, list)
            else ""
        )
        detail = (
            "Provider-managed tools and connectors were allowed only for the recorded "
            f"providers: {rendered_grants or 'none'}."
        )
    else:
        status = "unrecorded"
        detail = "This capture does not record provider-managed tool authority."
    return ["## External tool authority", "", f"Status: `{status}`", "", detail, ""]


def _repository_snapshot_lines(run_meta: dict[str, Any]) -> list[str]:
    """Render only a complete, internally consistent saved repository identity.

    ``repository_scope_audit`` is explanatory prose, not an authority source.
    Old or malformed metadata must not invent a repository identity in a
    report, so this deliberately uses the current machine-readable scope mode
    and the validated nested snapshot together.
    """
    mode = run_meta.get("repository_scope_mode")
    if mode not in {"automatic", "explicit"}:
        return []
    try:
        identity = SnapshotIdentity.from_meta(run_meta)
    except UsageError:
        return []
    if (
        identity.repo_root is None
        or identity.commit is None
        or identity.tree is None
        or (mode == "automatic" and not identity.artifact_bound_to_snapshot)
        or (mode == "explicit" and identity.artifact_bound_to_snapshot)
    ):
        return []
    binding = (
        "Git-blob-bound"
        if identity.artifact_bound_to_snapshot
        else "independently frozen; not Git-blob-bound"
    )
    return [
        "## Repository snapshot",
        "",
        f"Repository scope: {mode}",
        f"Repository root: {_code_span(str(identity.repo_root))}",
        f"Snapshot commit: {_code_span(identity.commit)}",
        f"Snapshot tree: {_code_span(identity.tree)}",
        f"Artifact digest: {_code_span(identity.artifact_hash)}",
        f"Artifact binding: {binding}",
        "",
    ]


def _gate_lines(run_meta: dict[str, Any]) -> list[str]:
    lines = [
        "## Gate decision",
        "",
        f"Decision: `{_escape_cell(run_meta.get('gate_decision'))}`",
        "",
    ]
    blockers = run_meta.get("gate_blocking_claims") or []
    if blockers:
        lines.extend(["Blocking claims:", ""])
        lines.extend(f"- {_code_span(str(claim_id))}" for claim_id in blockers)
        lines.append("")
    else:
        lines.extend(["Blocking claims: _(none)_", ""])
    lines.extend([f"Stop reason: `{_escape_cell(run_meta.get('stop_reason', 'unknown'))}`", ""])

    ceiling = run_meta.get("ceiling_hit")
    failed_or_skipped = any(
        friend.get("independent", True)
        and str(friend.get("status", "")).startswith(("failed: ", "skipped: "))
        for friend in run_meta.get("friends", [])
    )
    partial = bool(
        ceiling
        or run_meta.get("incomplete")
        or failed_or_skipped
        or run_meta.get("stop_reason")
        in {"auth-abort", "incomplete", "interrupted", "runtime-error"}
    )
    if partial:
        qualifier = f" after reaching `{_escape_cell(ceiling)}`" if ceiling else ""
        lines.extend(
            [
                "**Partial evidence caveat:** The run stopped or lost evidence"
                f"{qualifier}; do not treat this gate result as a complete review.",
                "",
            ]
        )
    else:
        lines.extend(["Evidence caveat: _(none)_", ""])
    return lines


def _workspace_asset_lines(run_meta: dict[str, Any]) -> list[str]:
    rows: list[tuple[object, dict[str, Any]]] = []
    for friend in run_meta.get("friends", []):
        for asset in friend.get("workspace_assets", []):
            if isinstance(asset, dict):
                rows.append((friend.get("name", "unknown"), asset))
    if not rows:
        return []
    lines = [
        "## Workspace assets",
        "",
        "| friend | source | target | expected SHA-256 | observed SHA-256 | status |",
        "|---|---|---|---|---|---|",
    ]
    for friend, asset in rows:
        lines.append(
            f"| {_escape_cell(friend)} | {_escape_cell(asset.get('source', 'unknown'))} | "
            f"{_escape_cell(asset.get('target', 'unknown'))} | "
            f"{_escape_cell(asset.get('expected_sha256') or 'unavailable')} | "
            f"{_escape_cell(asset.get('observed_sha256') or 'unavailable')} | "
            f"{_escape_cell(asset.get('status', 'unknown'))} |"
        )
    lines.append("")
    return lines


def _advisory_judge_keys(run_meta: dict[str, Any]) -> set[str]:
    """Ledger identities whose verdicts are advisory and excluded from
    settlement.

    `Verdict` carries no advisory field, so a judge's name alone does not
    answer the question the verdict section's own preamble raises. The
    roster rows do carry it, and they carry the (cli, lens, model, effort)
    tuple `friend_key` is built from, which is exactly what
    `Verdict.judge` holds.
    """
    keys: set[str] = set()
    for entry in run_meta.get("roster") or ():
        if not isinstance(entry, dict):
            continue
        advisory = entry.get("host_self_review", False) is True or (
            entry.get("independent", True) is not True
        )
        if not advisory:
            continue
        cli, lens = entry.get("cli"), entry.get("lens")
        if not isinstance(cli, str) or not isinstance(lens, str):
            continue
        model, effort = entry.get("model"), entry.get("effort")
        keys.add(
            _friend_key_values(
                cli,
                lens,
                model if isinstance(model, str) else None,
                effort if isinstance(effort, str) else None,
            )
        )
    return keys


def _render_verdict_sections(
    claims: list[Claim],
    verdicts: list[Verdict],
    states: dict[str, str],
    run_meta: dict[str, Any],
) -> list[str]:
    """The cross-examination half of the report: what each claim's state is,
    and -- for anything the judges could not settle -- what each side
    actually said.

    Deadlocks must be "reported as deadlocks with both sides quoted
    verbatim, never resolved by majority or orchestrator preference". That is
    the whole reason this section exists rather than a state column alone: a
    reader has to be able to see the disagreement and decide, because nothing
    in this tool is entitled to decide it for them.
    """
    advisory_judges = _advisory_judge_keys(run_meta)
    reported = reportedmodel.by_identity(run_meta)
    lines: list[str] = ["## Cross-examination", ""]
    if any(friend.get("host_self_review", False) for friend in run_meta.get("friends", [])):
        lines.extend(
            [
                "Host self-review verdicts are retained for audit but are advisory: "
                "they are excluded from settlement and quorum.",
                "",
            ]
        )
    if run_meta.get("ceiling_hit"):
        lines.append(
            f"**{_escape_block(str(run_meta['ceiling_hit']))}** — this run stopped at a "
            "ceiling. It has neither converged nor cleared anything; the states "
            "below are where it was interrupted."
        )
        lines.append("")
    lines.append(f"Rounds run: {run_meta.get('rounds_run', 1)}")
    if run_meta.get("incomplete"):
        lines.append("")
        lines.append(
            "A required friend failed during at least one round, so this run is "
            "**incomplete**: any claim below that looks settled was settled by a "
            "smaller judge set than the roster promised."
        )
    lines.append("")

    tally = Counter(states.values())
    lines.append("| state | claims |")
    lines.append("|---|---|")
    for state, count in sorted(tally.items()):
        lines.append(f"| {_escape_cell(state)} | {count} |")
    lines.append("")

    by_id = {claim.id: claim for claim in claims}
    unsettled = [cid for cid, state in states.items() if state in _NEEDS_BOTH_SIDES]
    if unsettled:
        lines.append("### Unsettled")
        lines.append("")
        lines.append(
            "Judges did not agree, or could not decide. Both sides are quoted as "
            "written — nothing here was resolved by majority."
        )
        lines.append("")
        for cid in sorted(unsettled):
            claim = by_id.get(cid)
            lines.append(f"#### {_code_span(cid)} — {_escape_cell(states[cid])}")
            lines.append("")
            if claim is not None:
                lines.append(f"**Claim:** {_escape_block(claim.claim)}")
                lines.append("")
            cast = [v for v in verdicts if v.claim_id == cid]
            if not cast:
                # The heading above promises both sides quoted verbatim.
                # Nothing is quoted here, so say why rather than leaving a
                # bare state under that promise.
                lines.append(
                    "*No verdict was cast on this claim: no friend on the roster "
                    "was independent of it, or none reported.*"
                )
                lines.append("")
            for verdict in cast:
                # Attributed AND marked. This section's own preamble says
                # host self-review verdicts are advisory and excluded from
                # settlement; naming the judge was half the fix, because
                # `Verdict` has no advisory field and a bare name still
                # forces a reader deciding a deadlock to cross-reference the
                # friends table further down to learn which of the two
                # quoted sides is the excluded one. Until then an advisory
                # verdict read as a second independent judge. `*(advisory)*`
                # is how `Claim.advisory` is already surfaced below.
                advisory = " *(advisory)*" if verdict.judge in advisory_judges else ""
                lines.append(
                    f"- **{_escape_cell(verdict.verdict)}** by "
                    f"{_code_span(verdict.judge)}"
                    f"{_escape_cell(reportedmodel.suffix(verdict.judge, reported))}{advisory} "
                    f"(confidence {_escape_cell(verdict.confidence)}, "
                    f"evidence {_escape_cell(verdict.evidence_assessment or 'not stated')}): "
                    f"{_escape_block(verdict.reasoning)}"
                )
                if verdict.counter_evidence:
                    lines.append(f"  - counter-evidence: {_escape_block(verdict.counter_evidence)}")
                if verdict.amended_claim:
                    lines.append(f"  - proposed amendment: {_escape_block(verdict.amended_claim)}")
            lines.append("")

    if run_meta.get("amendment_notes"):
        lines.append("### Amendments")
        lines.append("")
        for note in run_meta["amendment_notes"]:
            lines.append(f"- {_escape_block(str(note))}")
        lines.append("")
    return lines


_ARTIFACT_LABEL_BYTES = 240


def _artifact_label(value: object) -> str:
    """A bounded single-line inline-code label, never Markdown structure."""
    cleaned: list[str] = []
    for char in str(value):
        if char.isspace():
            cleaned.append(" ")
        elif unicodedata.category(char).startswith("C"):
            continue
        else:
            cleaned.append({"`": "&#96;", "#": "&#35;", "<": "&lt;", ">": "&gt;"}.get(char, char))
    compact = " ".join("".join(cleaned).split()) or "unnamed artifact"
    bounded: list[str] = []
    size = 0
    for char in compact:
        encoded = char.encode("utf-8")
        if size + len(encoded) > _ARTIFACT_LABEL_BYTES - 3:
            bounded.append("…")
            break
        bounded.append(char)
        size += len(encoded)
    return f"`{''.join(bounded)}`"


# A policy name compresses a claim about independence, and the compression is
# where overclaiming hides. Each result is printed next to the limit of what
# that policy actually checked, so a reader never has to infer it.
_QUALIFICATION_LIMITS: Final[dict[str, str]] = {
    "cross-provider": (
        "Verified two distinct provider families; model identities were not compared."
    ),
    "distinct-sessions": (
        "Verified separate worker invocations only; provider family and model were not compared."
    ),
    "distinct-models": (
        "Verified two distinct exact requested model identities; a requested model is "
        "a recorded provider request, not proof of the backend model that answered."
    ),
}


def _outcome_lines(run_meta: dict[str, Any]) -> list[str]:
    lifecycle_state = run_meta.get("lifecycle_state")
    if lifecycle_state == "terminal":
        lines = [
            "## Outcome",
            "",
            f"Stop reason: `{_escape_cell(run_meta['stop_reason'])}` · "
            f"Exit code: `{_escape_cell(run_meta['exit_code'])}` · "
            f"Converged: `{_escape_cell(run_meta['converged'])}`",
            "",
        ]
        advice = stopadvice.for_run(run_meta)
        if advice is not None:
            lines.extend([f"**Next:** {_escape_block(advice)}.", ""])
        if run_meta.get("mode") == "gate":
            lines.extend(_gate_lines(run_meta))
        return lines
    if lifecycle_state is not None:
        return [
            "## Outcome",
            "",
            f"Run state: `{_escape_cell(lifecycle_state)}`",
            "",
        ]
    return []


def _qualification_lines(run_meta: dict[str, Any]) -> list[str]:
    qualification = run_meta.get("qualification")
    if not isinstance(qualification, dict):
        return []
    policy = qualification.get("policy")
    qualified = qualification.get("qualified")
    families = qualification.get("provider_families")
    if not (isinstance(policy, str) and type(qualified) is bool and isinstance(families, list)):
        return []
    outcome = "qualified" if qualified else "not qualified"
    suffix = "; not cross-provider" if qualified and policy != "cross-provider" else ""
    return [
        "## Qualification",
        "",
        f"Roster is {outcome} under `{_escape_cell(policy)}`{suffix}.",
        "Provider families: " + ", ".join(_escape_cell(str(name)) for name in families),
        "",
        _QUALIFICATION_LIMITS.get(policy, ""),
        "",
        *(_escape_block(line) for line in reportedmodel.qualification_lines(run_meta)),
    ]


def _review_completeness_lines(run_meta: dict[str, Any]) -> list[str]:
    review_completeness = from_friends(run_meta.get("friends", []))
    if review_completeness is None:
        return []
    message = review_completeness["message"]
    assert isinstance(message, str)
    return [
        "## Review completeness",
        "",
        _escape_block(message),
        "",
        "No artifact conclusion follows from zero friend answers.",
        "",
    ]


def _friends_section_lines(run_meta: dict[str, Any]) -> list[str]:
    lines = [
        "## Friends",
        "",
        "| friend | role | independent | model | model source | effort | transport | "
        "write-protected | declared scope | OS-confined | status |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for friend in run_meta["friends"]:
        transport = friend.get("transport", "exec")
        write_protected = friend.get("write_protected", friend.get("readonly", False))
        declared_scope = friend.get("declared_scope", friend.get("scope", "unknown"))
        os_confined = friend.get("os_confined", False)
        independent = friend.get("independent", True)
        if friend.get("host_self_review", False):
            role = "host-self-review (advisory)"
        elif friend.get("fresh_host_worker", False):
            role = "fresh host-provider worker"
        elif not independent:
            role = "role unknown (advisory)"
        else:
            role = "independent reviewer"
        lines.append(
            f"| {_escape_cell(friend['name'])} | "
            f"{_escape_cell(role)} | "
            f"{_escape_cell(independent)} | "
            f"{_escape_cell(reportedmodel.cell(_model_display(friend, run_meta), friend))} | "
            f"{_escape_cell(_model_source_label(friend))} | "
            f"{_escape_cell(friend['effort'] or 'inherited')} | "
            f"{_escape_cell(transport)} | "
            f"{_escape_cell(write_protected)} | "
            f"{_escape_cell(declared_scope)} | "
            f"{_escape_cell(os_confined)} | "
            f"{_escape_cell(_status_with_hint(friend))} |"
        )
    if not run_meta["friends"]:
        lines.append("| _(no friends were spawned)_ |  |  |  |  |  |  |  |  |  |  |")
    else:
        lines.extend(["", reportedmodel.CAVEAT])
    read_exposed: list[str] = []
    exposed_seen: set[str] = set()
    for friend in run_meta["friends"]:
        name = _sanitize_display(friend["name"], single_line=True)
        # Confinement alone decides this. Write protection is irrelevant to
        # what a process may OPEN, and gating on it dropped the friend that
        # lost EVERY protection out of the warning the moment dispatch began
        # withdrawing `readonly` for a skipped sandbox: agy and codex under
        # --allow-unsandboxed-friend fell out while claude -- write-protected
        # and never confined -- stayed in, so the least protected friend read
        # as the safer one. An HTTP friend is excluded because it is a bare
        # model behind an endpoint with no subprocess and no filesystem.
        # A deliberate skip has no process and cannot acquire filesystem
        # authority. Keep genuine executions visible across other rounds.
        exposed = friend.get("transport", "exec") not in {
            "http",
            "not-dispatched",
        } and not friend.get("os_confined", False)
        if exposed and name not in exposed_seen:
            exposed_seen.add(name)
            read_exposed.append(name)
    if read_exposed:
        lines.extend(
            [
                "",
                "**Filesystem read scope:** " + "The following executable friends are not recorded "
                "as OS-confined: "
                + ", ".join(_escape_cell(name) for name in read_exposed)
                + ". If started, each retained same-user filesystem read access outside "
                "the declared prompt scope.",
            ]
        )
    lines.extend(_network_lines(run_meta["friends"]))
    lines.append("")
    return lines


def _status_with_hint(friend: dict[str, Any]) -> str:
    """The friend's status, plus how to allow a port its error says was blocked."""
    hint = egresshint.row_hint(friend)
    return f"{friend['status']}; {hint}" if hint else str(friend["status"])


def _network_lines(friends: list[dict[str, Any]]) -> list[str]:
    """Each OS-confined friend's network egress, and each change to it.

    Recorded per friend because the ports depend on that friend's own proxy
    and on provider-specific configuration, and the mechanism on the host.
    A resume re-reads the configured ports and proxy, so a later round can
    run under a different allowlist (the egress hint's own remedy does just
    that); the line names the round each one took effect in.
    """
    seen: dict[str, list[tuple[object, str, str]]] = {}
    for friend in friends:
        egress = friend.get("network_egress")
        if not isinstance(egress, str):
            continue
        non_tcp = friend.get("non_tcp_egress")
        non_tcp = non_tcp if isinstance(non_tcp, str) else None
        summary = netpolicy.egress_summary(
            egress, friend.get("allowed_ports", []), friend.get("allowed_port_ranges", []), non_tcp
        )
        history = seen.setdefault(friend["name"], [])
        if not history or history[-1][1] != summary:
            history.append((friend.get("round"), summary, netpolicy.non_tcp_note(egress, non_tcp)))
    if not seen:
        return []
    lines = ["", "**Network egress of OS-confined friends:**", ""]
    for name, history in seen.items():
        if len(history) == 1:
            text = history[0][1]
        else:
            # A non-TCP clause every round shares is said once, at the end.
            notes = {note for _, _, note in history}
            note = notes.pop() if len(notes) == 1 else ""
            text = (
                "; ".join(
                    f"{'round' if index == 0 else 'from round'} {round_no}: "
                    f"{summary.replace(note, '', 1) if note else summary}"
                    for index, (round_no, summary, _) in enumerate(history)
                )
                + note
            )
        lines.append(
            f"- {_escape_cell(_sanitize_display(name, single_line=True))}: "
            f"{_escape_cell(_sanitize_display(text, single_line=True))}"
        )
    return lines


def _tokens(value: object) -> str:
    return f"{value:,}" if type(value) is int else "unknown"


def _optional_tokens(value: object) -> str:
    """A reasoning or turn count, or a dash where the CLI does not report one."""
    return f"{value:,}" if type(value) is int else "-"


def _token_usage_lines(run_meta: dict[str, Any]) -> list[str]:
    """Per-friend, per-round token usage as each CLI reported it (#6).

    Cache read is a part of input, not an addition to it. A friend whose CLI
    reported nothing says why instead of showing a zero, and any such friend
    turns the total into a lower bound.
    """
    rows = [
        row for row in run_meta["friends"] if not str(row.get("status", "")).startswith("skipped: ")
    ]
    # A run written before usage was recorded has no usage fields at all;
    # a table of "not recorded" rows would say nothing it does not.
    if not any("usage" in row for row in rows):
        return []
    lines = [
        "## Token usage",
        "",
        "As reported by each friend's CLI. Cache read is part of input, and reasoning "
        "is part of output, not added to them. A dash means the CLI does not report "
        "that figure. Turns are model calls.",
        "",
        "| friend | round | input | cache read (of input) | output | "
        "reasoning (of output) | turns | total |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        name = _escape_cell(_sanitize_display(str(row["name"]), single_line=True))
        found = row.get("usage")
        if isinstance(found, dict):
            cells = " | ".join(
                [
                    *(
                        _tokens(found.get(field))
                        for field in ("input_tokens", "cache_read_tokens", "output_tokens")
                    ),
                    _optional_tokens(found.get("reasoning_tokens")),
                    _optional_tokens(found.get("turns")),
                    _tokens(found.get("total_tokens")),
                ]
            )
        else:
            reason = _sanitize_display(unavailable_reason(row), single_line=True)
            cells = f"unavailable: {_escape_cell(reason)} |  |  |  |  | "
        lines.append(f"| {name} | {_escape_cell(row.get('round', '?'))} | {cells} |")
    totals = summarize_usage(rows)
    total = totals["total_tokens"]
    runs = totals["reported"] + totals["unreported"]
    if total is None:
        summary = f"no friend run reported token usage (0 of {runs})."
    elif totals["complete"]:
        summary = f"{_tokens(total)} tokens across {runs} friend runs."
    else:
        summary = (
            f"at least {_tokens(total)} tokens: {totals['reported']} of {runs} friend runs "
            "reported usage, so the rest are not counted."
        )
    lines.extend(["", f"**Total:** {summary}", ""])
    return lines


def _downgrades_lines(run_meta: dict[str, Any]) -> list[str]:
    if not run_meta.get("downgrades"):
        return []
    lines = ["## Downgrades", ""]
    for note in run_meta["downgrades"]:
        lines.append(f"- {_escape_block(note)}")
    lines.append("")
    return lines


def _theme_proposals_lines(run_meta: dict[str, Any]) -> list[str]:
    proposals = run_meta.get("theme_proposals") or []
    if not proposals:
        return []
    lines = [
        "## Possible semantic duplicates",
        "",
        "These are advisory only. Every claim remains separate and independently "
        "addressable in the ledger.",
        "",
    ]
    for proposal in proposals:
        lines.append(
            f"- {_code_span(str(proposal['duplicate']))} may share a theme with "
            f"{_code_span(str(proposal['canonical']))} at "
            f"{_code_span(str(proposal['anchor']))} "
            f"(score {_code_span(str(proposal['score']))})."
        )
    lines.append("")
    return lines


def _findings_lines(
    claims: list[Claim],
    aliases: list[Alias],
    states: dict[str, str] | None,
    reported: dict[str, list[str]],
) -> list[str]:
    lines = ["## Findings", ""]
    if not claims:
        lines.append(
            "No findings were returned. This is not the same as a clean bill of "
            "health — check the friend table below for failures."
        )
        lines.append("")
        return lines

    ordered = sorted(claims, key=lambda c: (SEVERITY_ORDER.get(c.severity, 3), c.id))
    for claim in ordered:
        flag = " *(advisory)*" if claim.advisory else ""
        # The state belongs in the heading, not only in the table above: a
        # reader scrolling the findings must not read a refuted claim as a
        # live defect.
        state = (states or {}).get(claim.id)
        badge = f" — {state}" if state else ""
        lines.append(
            f"### {_escape_cell(claim.id)} — {_escape_cell(claim.severity)}"
            f"{flag}{_escape_cell(badge)}"
        )
        lines.append("")
        lines.append(f"**Claim:** {_escape_block(claim.claim)}")
        if claim.location:
            lines.append(f"**Location:** {_code_span(claim.location)}")
        lines.append(f"**Evidence:** {_escape_block(claim.evidence)}")
        lines.append(f"**Failure scenario:** {_escape_block(claim.failure_scenario)}")
        lines.append(f"**Suggested fix:** {_escape_block(claim.suggested_fix)}")
        if claim.supersedes:
            lines.append(f"**Supersedes:** {_code_span(claim.supersedes)} *(amended by judges)*")
        if claim.origin:
            corroborated = (
                f" *(corroborated by {len(claim.origin)} friends)*" if len(claim.origin) > 1 else ""
            )
            raised = ", ".join(reportedmodel.attribute(key, reported) for key in claim.origin)
            lines.append(f"**Raised by:** {_escape_block(raised)}{corroborated}")
        lines.append("")

    if aliases:
        lines.append("## Merged duplicates")
        lines.append("")
        for alias in aliases:
            lines.append(
                f"- {_code_span(alias.duplicate)} merged into {_code_span(alias.canonical)}"
            )
        lines.append("")
    return lines


def render(
    review: ReviewState,
    run_meta: dict[str, Any],
    states: dict[str, str] | None = None,
) -> str:
    claims = review.claims
    aliases = review.aliases
    verdicts = review.verdicts
    lines: list[str] = [
        f"# Adversarial review — {_artifact_label(run_meta['artifact'])}",
        "",
        f"Mode: {_code_span(str(run_meta['mode']))} · "
        f"profile: {_code_span(str(run_meta.get('profile', 'unrecorded')))} · "
        f"preset: {_code_span(str(run_meta['preset']))}",
        "",
    ]
    lines.extend(_outcome_lines(run_meta))
    lines.extend(_review_completeness_lines(run_meta))
    if states is not None:
        lines.extend(_render_verdict_sections(claims, verdicts or [], states, run_meta))
    lines.extend(_theme_proposals_lines(run_meta))
    lines.extend(_findings_lines(claims, aliases, states, reportedmodel.by_identity(run_meta)))
    lines.extend(_friends_section_lines(run_meta))
    lines.extend(guarantees.report_lines(run_meta))
    lines.extend(_token_usage_lines(run_meta))
    lines.extend(tokenbudget.report_lines(run_meta))
    lines.extend(_qualification_lines(run_meta))
    lines.extend(_downgrades_lines(run_meta))
    lines.extend(_repository_snapshot_lines(run_meta))
    lines.extend(_external_authority_lines(run_meta))
    lines.extend(_workspace_asset_lines(run_meta))
    return "\n".join(lines) + "\n"
