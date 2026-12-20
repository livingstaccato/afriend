"""Output schema, effort and usage parity across friends.

Every fixture named here was recorded from the installed CLI on 2026-12-19
(see each adapter TOML for the commands); no test makes a model call.

* ollama 0.32.14 takes a JSON schema in `format` and a thinking level in
  `think` -- `ollama_generate_schema_think.json`.
* pi 1.4.0 accepts any `--thinking` value but reports the level it ran at --
  `pi_thinking_level_{high,bogus}.ndjson`.
* opencode 2.5.1 takes effort as `model#variant` and refuses an unknown one
  -- `opencode_variant_unavailable.ndjson`.
* kimi 2.5.0 writes token usage only to its session log --
  `kimi_resume_hint_stdout.ndjson` and `kimi_session_usage.jsonl`.
* A pi judge whose last turn stopped on "length" holding only thinking --
  `pi_length_no_answer.ndjson`, trimmed from a real run-store capture.
"""

from dataclasses import replace
import json
import os
from pathlib import Path
import threading

import pytest

from afriend import guarantees, http_transport, normalize, sessionusage, usage
from afriend.adapters import Capability, FriendSpec, load_adapters
from afriend.authority import AuthorityDecision, ExternalToolPolicy
from afriend.claimschema import CLAIM_OUTPUT_SCHEMA, schema_path
from afriend.envelopes import envelope_error
from afriend.errors import UsageError
from afriend.outputcontrols import observed_effort, parse_output_controls
from afriend.paths import ADAPTER_DIR
from afriend.providerruntime import ConfinedSetup, runtime_for
from afriend.verdictschema import VERDICT_CONTRACT

FIXTURES = Path(__file__).parent / "fixtures"
REGISTRY = load_adapters(ADAPTER_DIR)


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


# --- ollama: schema and effort in the request body -------------------------


class _Capture:
    body: dict | None = None
    reply: str = ""


@pytest.fixture
def ollama_stub(monkeypatch):
    """Replace the wire with a recorder; the request body is what is tested."""

    def fake_worker(endpoint, payload, timeout_s, max_response_bytes, abort_event):
        _Capture.body = json.loads(payload)
        return ("ok", 200, _Capture.reply.encode("utf-8"), False)

    monkeypatch.setattr(http_transport, "_run_worker", fake_worker)
    _Capture.body = None
    _Capture.reply = _fixture("ollama_generate_schema_think.json")
    return _Capture


def _ollama_spec(effort=None):
    return FriendSpec(
        name="ollama-security-0",
        cli="ollama",
        lens="security",
        model="qwen3:0.6b",
        effort=effort,
        scope="doc",
        timeout=10,
    )


def _run_ollama(tmp_path, effort=None, schema=True):
    prompt = tmp_path / "prompt.txt"
    prompt.write_text("challenge this", encoding="utf-8")
    return http_transport.run_request(
        REGISTRY["ollama"],
        _ollama_spec(effort),
        prompt,
        10,
        schema_file=schema_path(tmp_path) if schema else None,
    )


def test_ollama_sends_the_round_schema_as_format(ollama_stub, tmp_path):
    _run_ollama(tmp_path)
    assert ollama_stub.body["format"] == CLAIM_OUTPUT_SCHEMA
    assert "think" not in ollama_stub.body


@pytest.mark.parametrize(
    ("effort", "think"), [("off", False), ("low", "low"), ("high", "high"), ("max", "max")]
)
def test_ollama_effort_is_the_think_field(ollama_stub, tmp_path, effort, think):
    _run_ollama(tmp_path, effort=effort)
    assert ollama_stub.body["think"] == think


def test_ollama_capability_reports_the_schema_enforced():
    decision = AuthorityDecision(ExternalToolPolicy.DENY, "denied", (), ("request",))
    cap = http_transport.capability_for(REGISTRY["ollama"], decision)
    assert cap.schema is True
    assert cap.effort == "native"


def test_an_empty_ollama_response_is_no_answer_with_its_done_reason(ollama_stub, tmp_path):
    ollama_stub.reply = json.dumps({"response": "", "done": True, "done_reason": "length"})
    result = _run_ollama(tmp_path)
    assert result.failure_reason == (
        "no answer: the endpoint returned an empty response (done_reason='length')"
    )


def test_ollama_usage_is_read_from_the_recorded_reply():
    found, reason = usage.extract(
        _fixture("ollama_generate_schema_think.json"), REGISTRY["ollama"].usage
    )
    assert reason is None
    assert found["input_tokens"] == 23 and found["output_tokens"] == 26


# --- pi: effort read back from the output ----------------------------------


@pytest.mark.parametrize(
    ("fixture", "observed"),
    [("pi_thinking_level_high.ndjson", "high"), ("pi_thinking_level_bogus.ndjson", "medium")],
)
def test_pi_reports_the_level_it_ran_at(fixture, observed):
    report = REGISTRY["pi"].controls.effort_report
    assert observed_effort(_fixture(fixture), report) == observed


def _pi_capability():
    return Capability(schema=False, readonly=True, effort="reported")


def test_a_matching_reported_level_is_verified():
    held = guarantees.row_fields(
        _pi_capability(),
        "high",
        _fixture("pi_thinking_level_high.ndjson"),
        REGISTRY["pi"].controls.effort_report,
        {"usage": {"input_tokens": 1}},
    )["guarantees"]
    assert held == {
        "output_schema": "prompt-only",
        "effort": "verified",
        "effort_observed": "high",
        "usage": "reported",
    }


def test_a_different_reported_level_is_a_mismatch_not_a_success():
    """`--thinking bogus` ran at medium. Asked for high and told medium, the
    row must say so rather than record the level afriend asked for."""
    held = guarantees.row_fields(
        _pi_capability(),
        "high",
        _fixture("pi_thinking_level_bogus.ndjson"),
        REGISTRY["pi"].controls.effort_report,
        {"usage": None},
    )["guarantees"]
    assert held["effort"] == "mismatch"
    assert held["effort_observed"] == "medium"
    assert held["usage"] == "unavailable"


def test_a_reported_level_missing_from_the_output_is_unconfirmed():
    assert guarantees.effort_state("high", "reported", None) == "unconfirmed"
    assert guarantees.effort_state(None, "reported", "off") == "cli-default"
    assert guarantees.effort_state("high", "native", None) == "native"


# --- honest no-answer failures ---------------------------------------------


def test_a_pi_turn_that_stopped_on_length_is_no_answer_not_a_shape_error():
    """15 of 22 "payload has no 'verdicts' array" failures in one run store
    were pi streams with no answer event at all. This one ran out of context
    (its final turn: 196,312 input tokens, one thinking block, stopReason
    "length")."""
    adapter = REGISTRY["pi"]
    result = normalize.normalize(
        _fixture("pi_length_no_answer.ndjson"),
        envelope=adapter.envelope,
        structured_output=adapter.structured_output,
        contract=VERDICT_CONTRACT,
    )
    assert result.succeeded is False
    assert result.errors == [
        "no answer: the friend's output held no answer event; its last turn stopped on "
        "'length' (the model hit its output or context-length limit)"
    ]


def test_a_pi_aborted_turn_names_its_stop_reason():
    adapter = REGISTRY["pi"]
    result = normalize.normalize(
        _fixture("pi_turn_aborted.ndjson"),
        envelope=adapter.envelope,
        structured_output=adapter.structured_output,
    )
    assert result.succeeded is False
    assert "stopped on 'aborted'" in result.errors[-1]


@pytest.mark.parametrize("raw", ["", "  \n", "\x1b[0m\n"])
def test_empty_output_is_no_answer(raw):
    result = normalize.normalize(raw, envelope=REGISTRY["pi"].envelope)
    assert result.errors == ["no answer: the friend printed nothing"]


def test_a_real_answer_with_a_shape_error_keeps_its_shape_diagnosis():
    """The no-answer wording is only for output with NO answer: a friend
    that did answer, in the wrong shape, must still be told what was wrong.
    Here a findings answer arrives where verdicts were asked for."""
    adapter = REGISTRY["pi"]
    result = normalize.normalize(
        _fixture("pi_success_findings.ndjson"),
        envelope=adapter.envelope,
        structured_output=adapter.structured_output,
        contract=VERDICT_CONTRACT,
    )
    assert result.succeeded is False
    assert result.errors
    assert not any(error.startswith("no answer") for error in result.errors)


# --- opencode: effort as a model variant -----------------------------------


def test_an_unknown_opencode_variant_reads_as_opencode_said_it():
    raw = _fixture("opencode_variant_unavailable.ndjson")
    assert envelope_error(raw, REGISTRY["opencode"].envelope) == (
        "Variant unavailable for verda/glm-5-4: bogus"
    )


# --- kimi: usage from the session log --------------------------------------


def _kimi_home(tmp_path: Path, log: str | None = None) -> Path:
    home = tmp_path / "kimi-code"
    agents = home / "sessions" / "wd_review_0123" / _session() / "agents" / "main"
    agents.mkdir(parents=True)
    (agents / "wire.jsonl").write_text(
        log if log is not None else _fixture("kimi_session_usage.jsonl"), encoding="utf-8"
    )
    return home


def _session() -> str:
    found = sessionusage.session_id(_fixture("kimi_resume_hint_stdout.ndjson"))
    assert found is not None
    return found


def test_kimi_usage_is_collected_from_the_session_its_stdout_names(tmp_path):
    home = _kimi_home(tmp_path)
    stdout = _fixture("kimi_resume_hint_stdout.ndjson")
    log = sessionusage.kimi_usage_log(home, stdout)
    assert log and all('"usage.record"' in line for line in log.splitlines())
    found, reason = usage.extract(f"{stdout}\n{log}", REGISTRY["kimi"].usage)
    assert reason is None
    assert found["total_tokens"] == 40359 and found["turns"] == 1


def test_kimi_runtime_reads_the_private_home_when_confined(tmp_path):
    home = _kimi_home(tmp_path)
    setup = ConfinedSetup(adapter_reads=(), seeded_home=home)
    log = runtime_for("kimi").usage_log(setup, _fixture("kimi_resume_hint_stdout.ndjson"), {})
    assert '"usage.record"' in log
    assert runtime_for("pi").usage_log(setup, "", {}) == ""


def test_a_stdout_without_a_session_reads_nothing(tmp_path):
    assert sessionusage.kimi_usage_log(_kimi_home(tmp_path), '{"role":"assistant"}') == ""


def test_a_forged_session_id_is_not_followed(tmp_path):
    hint = '{"role":"meta","type":"session.resume_hint","session_id":"../../etc"}'
    assert sessionusage.session_id(hint) is None


@pytest.mark.posix_only(reason="symlinks and FIFOs")
def test_a_symlinked_or_special_log_is_not_read(tmp_path):
    home = _kimi_home(tmp_path)
    stdout = _fixture("kimi_resume_hint_stdout.ndjson")
    wire = next(home.rglob("wire.jsonl"))
    secret = tmp_path / "secret.jsonl"
    secret.write_text('{"type":"usage.record","usage":{"output":1}}\n', encoding="utf-8")
    wire.unlink()
    wire.symlink_to(secret)
    assert sessionusage.kimi_usage_log(home, stdout) == ""
    wire.unlink()
    os.mkfifo(wire)
    done = threading.Event()
    result: list[str] = []

    def read():
        result.append(sessionusage.kimi_usage_log(home, stdout))
        done.set()

    threading.Thread(target=read, daemon=True).start()
    assert done.wait(5), "a FIFO in the friend's home must not block the runner"
    assert result == [""]


@pytest.mark.posix_only(reason="symlinks")
def test_a_symlinked_sessions_directory_is_not_followed(tmp_path):
    """The friend can write its home: `sessions` pointing at another session
    tree used to be listed and read on the host."""
    elsewhere = _kimi_home(tmp_path / "elsewhere")
    home = tmp_path / "kimi-code"
    home.mkdir()
    (home / "sessions").symlink_to(elsewhere / "sessions")
    assert sessionusage.kimi_usage_log(home, _fixture("kimi_resume_hint_stdout.ndjson")) == ""


def test_every_log_read_shares_one_byte_budget(tmp_path, monkeypatch):
    """64 agents x many workdirs each read up to the per-file cap used to add
    up to gigabytes in memory."""
    monkeypatch.setattr(sessionusage, "_MAX_LOG_BYTES", 200)
    line = '{"type":"usage.record","usage":{"output":1}}\n'
    home = _kimi_home(tmp_path, line * 3)
    session = next(home.rglob("agents"))
    for index in range(5):
        extra = session / f"sub{index}"
        extra.mkdir()
        (extra / "wire.jsonl").write_text(line * 3, encoding="utf-8")
    log = sessionusage.kimi_usage_log(home, _fixture("kimi_resume_hint_stdout.ndjson"))
    assert 0 < len(log.encode()) <= 200


# --- declarations ----------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"request_schema_field": "format"}, "need transport = 'http'"),
        ({"effort_report": {"match": "x"}}, "exactly match_field, match and path"),
    ],
)
def test_malformed_output_controls_are_refused(data, message):
    with pytest.raises(UsageError, match=message):
        parse_output_controls(data, source="t", transport="exec", effort_kind="native", effort={})


def test_reported_effort_needs_a_report_and_back():
    with pytest.raises(UsageError, match="go together"):
        parse_output_controls({}, source="t", transport="exec", effort_kind="reported", effort={})


def test_an_http_effort_level_must_be_one_json_literal():
    with pytest.raises(UsageError, match="one JSON literal"):
        parse_output_controls(
            {"request_effort_field": "think"},
            source="t",
            transport="http",
            effort_kind="native",
            effort={"low": ["low"]},
        )


def test_a_variant_adapter_carries_no_effort_argv():
    with pytest.raises(UsageError, match="carry no argv"):
        parse_output_controls(
            {"effort_model_suffix": "#"},
            source="t",
            transport="exec",
            effort_kind="native",
            effort={"low": ["--x"]},
        )


@pytest.mark.parametrize(
    ("cli", "schema", "effort"),
    [
        ("claude", "enforced", "native"),
        ("codex", "enforced", "native"),
        ("omp", "enforced", "native"),
        ("agy", "enforced", "native"),
        ("ollama", "enforced", "native"),
        ("pi", "prompt-only", "reported"),
        ("kimi", "prompt-only", "none"),
        ("opencode", "prompt-only", "native"),
    ],
)
def test_doctor_declares_each_friends_guarantees(cli, schema, effort):
    assert guarantees.declared(REGISTRY[cli]) == {
        "output_schema": schema,
        "effort_control": effort,
        "usage": "reported",
    }


# --- persisted rows and the report -----------------------------------------


def _row(**over):
    row = {
        "name": "pi-ops-0",
        "round": 2,
        "effort": "high",
        "guarantees": {
            "output_schema": "prompt-only",
            "effort": "mismatch",
            "effort_observed": "medium",
            "usage": "reported",
        },
    }
    row.update(over)
    return row


def test_row_guarantees_are_validated():
    assert guarantees.row_error({"name": "x"}) is None
    assert guarantees.row_error(_row()) is None
    assert guarantees.row_error(_row(guarantees={"effort": "native"})) is not None
    bad = _row()
    bad["guarantees"] = {**bad["guarantees"], "effort": "maybe"}
    assert guarantees.row_error(bad) == "guarantees holds an unknown state"


def test_the_report_names_a_mismatch_plainly():
    lines = guarantees.report_lines({"friends": [_row()]})
    assert lines[0] == "## Output guarantees"
    assert (
        "| pi-ops-0 | 2 | prompt-only | mismatch: asked high, ran at medium | reported |" in lines
    )


def test_a_run_without_guarantees_renders_no_section():
    assert guarantees.report_lines({"friends": [{"name": "x", "round": 1}]}) == []


def test_saved_rows_with_guarantees_pass_the_resume_contract():
    from afriend.runmeta_contract import normalize_friend_rows

    good = {**_row(), "status": "ok", "model": None}
    assert normalize_friend_rows([good], {"pi-ops-0"}) == [good]
    bad = replace_guarantees(good, usage="sometimes")
    with pytest.raises(UsageError, match="unknown state"):
        normalize_friend_rows([bad], {"pi-ops-0"})


def replace_guarantees(row, **changes):
    return {**row, "guarantees": {**row["guarantees"], **changes}}


def test_an_adapter_copy_with_unverified_effort_still_loads():
    """`unverified` stays a valid declaration for a future CLI."""
    adapter = replace(REGISTRY["claude"], effort_kind="unverified")
    assert guarantees.declared(adapter)["effort_control"] == "unverified"
