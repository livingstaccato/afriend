"""Dispatch a friend over HTTP instead of by executing a CLI.

`ollama` is the reason this exists. It has a CLI, but `ollama run` writes
ANSI control codes into its own payload (see the note atop ollama.toml), so
the HTTP API is the only interface that returns clean text. There is no
process to spawn, so none of spawn.py applies: no process group, no
descendants, no reaping.

The result type is deliberately the same `SpawnResult` the exec transport
returns, so everything downstream -- normalize, the claim pipeline, the
report's friend table, run.json -- stays transport-agnostic. Fields that
have no meaning here are filled honestly rather than plausibly:

* `argv` records the request as `[POST, <endpoint>, <model>]`. It is not a
  command line and is never executed; it exists so run.json and the
  per-friend `.meta` file say what was actually dispatched.
* `exit_code` is the HTTP status on a response, and None when no response
  was obtained at all -- matching the exec transport, where None means the
  process never ran.
* `orphans_suspected` is always False. It is not "no orphans were detected";
  an HTTP request cannot leave a descendant behind, so the question does not
  arise.
* `os_confined` is always False. No local executable receives the prompt, so
  OS process confinement is not applicable; `transport="http"` preserves
  that distinction in the report.

Requests use urllib from the stdlib. The project ships no runtime
dependencies, and adding one for a single POST would be a poor trade.
"""

import contextlib
from http.client import HTTPMessage
import json
import multiprocessing
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from pathlib import Path
import threading
import time
from typing import IO, cast
import urllib.error
from urllib.parse import urlparse, urlunparse
import urllib.request

from .adapters import Adapter, Capability, FriendSpec
from .authority import AuthorityDecision
from .claimschema import CLAIM_CONTRACT
from .contracts import PayloadContract
from .normalize import NormalizeResult, no_answer_reason, normalize
from .outputcontrols import http_effort_value
from .spawn import MAX_OUTPUT_BYTES, SpawnResult

# How often the abort flag is consulted while a request is in flight.
# Matches spawn's poll cadence so a cancelled run ends at the same pace
# whichever transport its friends use.
_ABORT_POLL_S = 0.05

# ollama returns the model's text under this key for a non-streaming
# /api/generate call. Declared here rather than as an Envelope on the
# adapter because it is a property of this transport's request shape --
# `stream: false` is what makes the reply a single object with this key --
# not of some CLI's output wrapper.
_OLLAMA_RESPONSE_KEY = "response"


def response_text(body: str) -> str:
    """The model's answer inside ollama's reply wrapper, else the whole body.

    The text `normalize` reads for an http friend. Shared with judging
    recovery, which re-reads a captured body and must see what the live
    round saw.
    """
    try:
        parsed_body = json.loads(body)
    except json.JSONDecodeError:
        return body
    if isinstance(parsed_body, dict) and isinstance(parsed_body.get(_OLLAMA_RESPONSE_KEY), str):
        return cast(str, parsed_body[_OLLAMA_RESPONSE_KEY])
    return body


# Only these schemes are ever dispatched to. An adapter record is
# repository-controlled data (the allowlist trust model): a `file://` or
# `gopher://` endpoint slipping through urllib would be a capability the
# roster was never supposed to grant.
_ALLOWED_SCHEMES = frozenset({"http", "https"})
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})

_WireResult = tuple[str, int | None, bytes | str, bool]


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse all HTTP/FTP redirects rather than following untrusted Location headers."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        raise urllib.error.HTTPError(
            req.full_url,
            code,
            f"HTTP redirects are not permitted ({code})",
            headers,
            fp,
        )


def _build_opener(url: str) -> urllib.request.OpenerDirector:
    """Build an opener that blocks redirects and bypasses proxies for loopback hosts."""
    hostname = (urlparse(url).hostname or "").lower()
    if hostname in _LOOPBACK_HOSTS:
        return urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            _NoRedirectHandler(),
        )
    return urllib.request.build_opener(_NoRedirectHandler())


def _sanitize_url(url: str) -> str:
    """Strip userinfo, query parameters, and fragments before logging/recording."""
    parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        return url
    hostname = parsed.hostname or ""
    host_part = f"[{hostname}]" if ":" in hostname else hostname
    try:
        port = parsed.port
    except ValueError:
        port = None
    netloc = f"{host_part}:{port}" if port is not None else host_part
    return urlunparse((parsed.scheme, netloc, parsed.path, "", "", ""))


def _failure(
    argv: list[str],
    duration: float,
    reason: str,
    status: int | None = None,
    diagnostic: str | None = None,
    *,
    orphans_suspected: bool = False,
) -> SpawnResult:
    """A SpawnResult for a request that produced no usable answer.

    Mirrors spawn._early_failure: a friend that fails must come back as a
    result, never as an exception, because commands.run dispatches friends
    concurrently and one raising would take down the whole run.
    """
    return SpawnResult(
        argv=argv,
        exit_code=status,
        stdout="",
        stderr=diagnostic if diagnostic is not None else reason,
        duration_s=duration,
        timed_out=reason == "timeout",
        result=NormalizeResult(None, [reason], False),
        failure_reason=reason,
        orphans_suspected=orphans_suspected,
        os_confined=False,
    )


def probe(endpoint: str, timeout_s: float = 2.0) -> bool:
    """Return whether the endpoint's host answers at all.

    Used by roster discovery in place of the `shutil.which` check the exec
    transport uses: "is this friend available" means a reachable server
    here, not a binary on PATH. Deliberately requests the API root rather
    than the generate path -- a bare GET to /api/generate is a malformed
    request, and a 404 from a *live* server would otherwise read as
    unreachable.
    """
    parsed = urlparse(endpoint)
    if parsed.scheme not in _ALLOWED_SCHEMES or not parsed.netloc:
        return False
    root = f"{parsed.scheme}://{parsed.netloc}/"
    opener = _build_opener(root)
    try:
        # Scheme is checked against _ALLOWED_SCHEMES above, redirects are
        # disabled, and loopback hosts bypass ambient proxy settings.
        with opener.open(root, timeout=timeout_s):
            return True
    except urllib.error.HTTPError:
        # Any HTTP status is proof something is listening and speaking HTTP,
        # which is the only question being asked here.
        return True
    except (urllib.error.URLError, OSError, ValueError):
        return False


def capability_for(adapter: Adapter, authority: AuthorityDecision) -> Capability:
    """Capability of an HTTP friend, reported honestly.

    `readonly=False` is the interesting one, and it is not an oversight. A
    read-only capability in this project means "the friend was given a flag
    that constrains what it may touch" -- something this runner emitted and
    can point at. A bare model behind /api/generate has no filesystem access
    to constrain, so there is no such flag and nothing was enforced. Saying
    True would claim an enforcement that does not exist, which is exactly
    the drift capability reporting exists to prevent. Containment for these
    friends comes from doc scope (they are handed only the artifact text),
    not from a capability.
    """
    return Capability(
        # Enforced by the endpoint when the request carries the schema: ollama
        # constrains decoding to `format` (measured: a schema-bound reply).
        schema=bool(adapter.controls.request_schema_field),
        readonly=False,
        effort=adapter.effort_kind,
        external_tools=authority.status,
        external_tool_sources=authority.sources,
        deny_external_tools_argv=authority.argv,
    )


def _request_worker(
    endpoint: str,
    payload: bytes,
    timeout_s: int,
    max_response_bytes: int,
    send: Connection,
) -> None:
    request = urllib.request.Request(
        endpoint,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    opener = _build_opener(endpoint)
    try:
        with opener.open(request, timeout=timeout_s) as response:
            send.send(("ok", response.status, response.read(max_response_bytes + 1)))
    except TimeoutError:
        send.send(("timeout", None, "timeout"))
    except urllib.error.HTTPError as exc:
        body = exc.read(501).decode("utf-8", errors="replace")[:500]
        send.send(("http-error", exc.code, body))
    except (urllib.error.URLError, OSError, ValueError) as exc:
        send.send(("unreachable", None, str(exc)))
    finally:
        send.close()


def _stop_worker(worker: BaseProcess) -> bool:
    """Terminate the HTTP helper process; return True if it survived kill."""
    with contextlib.suppress(OSError, ValueError):
        worker.terminate()
    worker.join(0.25)
    if worker.is_alive():
        with contextlib.suppress(OSError, ValueError):
            worker.kill()
        worker.join(0.25)
    return worker.is_alive()


def _run_worker(
    endpoint: str,
    payload: bytes,
    timeout_s: int,
    max_response_bytes: int,
    abort_event: threading.Event | None,
) -> _WireResult:
    ctx = multiprocessing.get_context("spawn")
    receive, send = ctx.Pipe(duplex=False)
    worker = ctx.Process(
        target=_request_worker,
        args=(endpoint, payload, timeout_s, max_response_bytes, send),
        name="afriend-http",
        daemon=True,
    )
    worker.start()
    send.close()
    deadline = time.monotonic() + timeout_s
    result: _WireResult | None = None
    orphans = False
    try:
        while True:
            if abort_event is not None and abort_event.is_set():
                orphans = _stop_worker(worker)
                result = ("aborted", None, "aborted", orphans)
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                orphans = _stop_worker(worker)
                result = ("timeout", None, "timeout", orphans)
                break
            # Check for exit before looking for an answer. In the other order
            # a helper that answered and exited in between lost its answer.
            exited = not worker.is_alive()
            try:
                if receive.poll(0 if exited else min(_ABORT_POLL_S, remaining)):
                    kind, status, data = cast(tuple[str, int | None, bytes | str], receive.recv())
                    result = (kind, status, data, False)
                    break
            except (EOFError, OSError):
                # Windows reports a closed pipe from poll() as an OSError.
                result = ("unreachable", None, "HTTP helper closed without a result", False)
                break
            if exited:
                result = ("unreachable", None, "HTTP helper exited without a result", False)
                break
    finally:
        receive.close()
        if worker.is_alive() and _stop_worker(worker):
            orphans = True
    assert result is not None
    if orphans and not result[3]:
        return (result[0], result[1], result[2], True)
    return result


def _request_body(
    adapter: Adapter,
    spec: FriendSpec,
    model: str,
    prompt: str,
    schema_file: Path | None,
) -> dict[str, object]:
    body: dict[str, object] = {
        "model": model,
        "prompt": prompt,
        # A streamed reply arrives as one JSON object per token, which
        # would have to be reassembled before anything could parse it.
        "stream": False,
    }
    controls = adapter.controls
    if controls.request_schema_field and schema_file is not None:
        # The same schema file an exec friend's schema flag is handed, as an
        # object: ollama's `format` takes the JSON schema itself.
        body[controls.request_schema_field] = json.loads(schema_file.read_text(encoding="utf-8"))
    # setup's validate_effort already refused a level the adapter lacks.
    if spec.effort in adapter.effort and controls.request_effort_field:
        body[controls.request_effort_field] = http_effort_value(adapter.effort, spec.effort)
    return body


# ollama cuts a prompt longer than the model's context to about half that
# context and says so only in its server log ("truncating input prompt");
# the reply carries no flag. What it does carry is `prompt_eval_count`, the
# tokens the model actually read -- the whole prompt even when ollama reused
# its cache (ollama.toml). Measured against ollama 0.32.14 with
# qwen2.5:1.5b on 2026-12-19: untruncated English prompts read at 3.1
# characters per token, and a 14689-character prompt (4719 tokens) cut to a
# 4096 context came back with prompt_eval_count 2050 -- 7.2 characters per
# token (tests/fixtures/ollama_generate_truncated.json). A prompt that reads
# at more than _MAX_CHARS_PER_TOKEN characters per evaluated token was
# almost certainly not all read. The converse does not hold: the calibration
# is English, and text that tokenizes densely (CJK prose at about two
# characters a token, symbol-heavy code) can lose half its tokens and still
# read under the threshold, so a miss is silent. The docs say so rather than
# letting no downgrade read as proof. Below _MIN_TRUNCATED_TOKENS a count is not
# judged at all: truncation leaves half a context, and no model ollama runs
# has a context under 512, so a smaller count is a short prompt read whole.
_MAX_CHARS_PER_TOKEN = 6
_MIN_TRUNCATED_TOKENS = 256


def input_truncation(body: str, prompt: str) -> str | None:
    """Why an ollama reply suggests the model read only part of its prompt,
    or None. A heuristic, named as one: the reply has no truncation flag."""
    try:
        parsed = json.loads(body)
    except (ValueError, RecursionError):
        return None
    if not isinstance(parsed, dict):
        return None
    read = parsed.get("prompt_eval_count")
    if type(read) is not int or read < _MIN_TRUNCATED_TOKENS:
        return None
    if len(prompt) <= read * _MAX_CHARS_PER_TOKEN:
        return None
    return (
        f"the model read {read} prompt tokens of a {len(prompt)}-character prompt, "
        f"more than {_MAX_CHARS_PER_TOKEN} characters a token: ollama likely cut the "
        "prompt to fit the model's context window and the friend reviewed only part "
        "of it. Raise the model's context (the num_ctx parameter in its Modelfile, or "
        "OLLAMA_CONTEXT_LENGTH for the server) and re-run"
    )


def parsed_done_reason(body: str) -> object:
    try:
        parsed = json.loads(body)
    except (ValueError, RecursionError):
        return None
    return parsed.get("done_reason") if isinstance(parsed, dict) else None


def run_request(
    adapter: Adapter,
    spec: FriendSpec,
    prompt_file: Path,
    timeout_s: int,
    contract: PayloadContract = CLAIM_CONTRACT,
    max_response_bytes: int = MAX_OUTPUT_BYTES,
    abort_event: threading.Event | None = None,
    schema_file: Path | None = None,
) -> SpawnResult:
    """POST the prompt to the adapter's endpoint and normalize the reply.

    `contract` selects which payload kind the reply is read as, exactly as it
    does for the exec transport -- an HTTP friend judges in a crossexam round
    like any other.

    `max_response_bytes` bounds the reply the same way spawn bounds a
    subprocess's stdout, and for the same reason: the timeout limits how
    long a request may take, not how much memory its answer may cost. A
    local model server looping on generation is the realistic way to reach
    it. The HTTPError path below has capped its body at 500 bytes all
    along -- it was the success path, the one that reads an unbounded body,
    that had no ceiling."""
    endpoint = adapter.endpoint
    safe_endpoint = _sanitize_url(endpoint)
    model = spec.model or ""
    argv = ["POST", safe_endpoint, model or "<default-model>"]
    started = time.monotonic()

    parsed = urlparse(endpoint)
    if parsed.scheme not in _ALLOWED_SCHEMES:
        return _failure(
            argv,
            time.monotonic() - started,
            f"refusing non-http endpoint scheme {parsed.scheme!r} for cli {adapter.name!r}",
        )
    if not model:
        # ollama has no default model; omitting it yields a 400 whose body
        # explains nothing useful. Fail before the call with the fix.
        return _failure(
            argv,
            time.monotonic() - started,
            f"cli {adapter.name!r} requires an explicit model "
            f"(no default exists); pass one in the roster",
        )

    prompt = prompt_file.read_text(encoding="utf-8")
    payload = json.dumps(_request_body(adapter, spec, model, prompt, schema_file)).encode("utf-8")

    # The request runs on a worker so `abort_event` can end the wait. The
    # exec transport has honoured it since signal handling was added -- a
    # cancelled run must not leave a friend running, and must not make the
    # operator wait out a timeout they already interrupted. This transport
    # ignored it entirely: `urlopen` blocks, so Ctrl-C on a run with an
    # ollama friend sat until the network deadline expired.
    #
    kind, status, payload_or_reason, orphans_suspected = _run_worker(
        endpoint, payload, timeout_s, max_response_bytes, abort_event
    )
    if kind == "aborted":
        return _failure(
            argv, time.monotonic() - started, "aborted", orphans_suspected=orphans_suspected
        )
    if kind == "timeout":
        return _failure(
            argv, time.monotonic() - started, "timeout", orphans_suspected=orphans_suspected
        )
    if kind == "http-error":
        reason = cast(str, payload_or_reason)
        return _failure(
            argv,
            time.monotonic() - started,
            f"http {status}",
            status=status,
            diagnostic=f"http {status}: {reason.strip()}",
            orphans_suspected=orphans_suspected,
        )
    if kind == "unreachable":
        reason = cast(str, payload_or_reason)
        return _failure(
            argv,
            time.monotonic() - started,
            "endpoint unreachable",
            diagnostic=f"endpoint unreachable: {safe_endpoint} ({reason})",
            orphans_suspected=orphans_suspected,
        )
    raw = cast(bytes, payload_or_reason)
    if len(raw) > max_response_bytes:
        return _failure(
            argv,
            time.monotonic() - started,
            f"response exceeded {max_response_bytes} bytes",
            status,
            orphans_suspected=orphans_suspected,
        )
    body = raw.decode("utf-8", errors="replace")

    duration = time.monotonic() - started

    # Pull the model's text out of ollama's own wrapper. A reply that is not
    # the shape this transport asked for falls through to normalizing the
    # whole body, for the same reason normalize() retries a raw scan when an
    # envelope yields nothing: a body that happens to contain a valid
    # findings object must not be discarded because its wrapper was
    # unexpected.
    text = response_text(body)
    result = normalize(
        text,
        envelope=adapter.envelope,
        structured_output=adapter.structured_output,
        contract=contract,
    )
    if not result.succeeded and not text.strip():
        # An empty `response` is no answer, not a malformed one; ollama's
        # `done_reason` says why ("length" when generation hit its limit).
        done = parsed_done_reason(body)
        detail = f"the endpoint returned an empty response (done_reason={done!r})"
        result = NormalizeResult(None, [no_answer_reason(detail)], False)
    return SpawnResult(
        argv=argv,
        exit_code=status,
        stdout=body,
        stderr="",
        duration_s=duration,
        timed_out=False,
        result=result,
        failure_reason=None if result.succeeded else "; ".join(result.errors) or "unusable output",
        orphans_suspected=orphans_suspected,
        os_confined=False,
        input_truncated=input_truncation(body, prompt),
    )
