"""Live progress for a run, written to stderr.

No spec section asks for this. It exists because a crossexam is silent for
tens of minutes and a silent run is indistinguishable from a hung one.
Measured on this project's own source: one codex friend took 357 seconds in
a single round, against a default `--timeout` of 900 -- and three friends
across three rounds is the normal case, not the tail. The only thing the
runner printed in all that time was the run directory, after it was over.

**stderr, never stdout.** `afriend run` prints the run directory on stdout
and nothing else, so a caller can do `cd "$(afriend run spec.md)"`. Progress
sharing that stream would corrupt the one machine-readable thing the command
produces. Every write here goes to the stream this reporter was handed,
which defaults to stderr and is a parameter only so tests can read it back.

**The heartbeat is the part that matters.** A friend that has said nothing
for six minutes looks exactly like a friend that died, and the lifecycle
lines alone cannot tell them apart: they are emitted when something happens,
and the whole problem is that nothing is happening. So a background thread
names what is still outstanding and how long it has been outstanding, which
is the difference between "slow" and "stuck".
"""

from dataclasses import dataclass, field
from pathlib import Path
import shlex
import sys
import threading
import time
from typing import Any, TextIO

from . import telemetry, termstyle
from .adapters import FriendSpec
from .errors import UsageError
from .estimate import Estimate, describe, total_line
from .events import EventRecord, EventWriter
from .modeldisplay import MODEL_SOURCE_LABELS, PROVIDER_DISPLAY_NAMES
from .qualification import Qualification

# How often the heartbeat names what is still in flight. Thirty seconds is
# chosen against the thing being waited on: friends take minutes, so a
# shorter interval is noise that scrolls the lifecycle lines away, and a
# longer one leaves a stall unreported for longer than a person will wait
# before reaching for Ctrl-C.
DEFAULT_HEARTBEAT_S = 30.0

# How often the heartbeat thread wakes to check whether it should stop. It
# is deliberately much shorter than the interval: a round that ends two
# seconds after a heartbeat must not keep a thread alive for the remaining
# twenty-eight, or the process lingers after its work is done.
_TICK_S = 0.5
# A roster lens is intentionally free text. Lifecycle events are not a
# second place to persist it: an arbitrary lens could contain a credential
# or other user content, so every dispatched friend receives this fixed,
# descriptive label instead.
_LIFECYCLE_LENS = "configured"
_PUBLIC_ROLES = frozenset(
    {"ops", "security", "testability", "spec-vs-reality", "assumptions", "scope"}
)
_MODEL_SOURCE_LABELS = MODEL_SOURCE_LABELS
_PROVIDER_DISPLAY_NAMES = PROVIDER_DISPLAY_NAMES


def format_duration(seconds: float) -> str:
    """`357.1` -> `5m57s`. Minutes because that is the scale friends run at;
    reporting 357s makes a reader do the division that matters."""
    total = int(seconds)
    if total < 60:
        return f"{total}s"
    return f"{total // 60}m{total % 60:02d}s"


@dataclass
class _InFlight:
    started: float
    timeout_s: int
    provider: str
    lens: str
    round_no: int


@dataclass
class Progress:
    """Threadsafe stderr reporter for one run.

    Every method is a no-op when `enabled` is False, so callers never guard
    a call site with an `if`. That is not only tidier -- a guarded reporter
    grows conditionals in the dispatch path, which is the one place in this
    runner where a stray exception costs a whole round's work.
    """

    stream: TextIO = field(default_factory=lambda: sys.stderr)
    enabled: bool = True
    heartbeat_s: float = DEFAULT_HEARTBEAT_S
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _in_flight: dict[str, _InFlight] = field(default_factory=dict, repr=False)
    _stop: threading.Event = field(default_factory=threading.Event, repr=False)
    _beat: threading.Thread | None = field(default=None, repr=False)
    event_writer: EventWriter | None = field(default=None, repr=False)
    _terminal_event_written: bool = field(default=False, repr=False)
    _roster_announced: bool = field(default=False, repr=False)
    _phase: str = field(default="reviewing", init=False)
    _run_mode: str = field(default="unknown", init=False)
    _run_profile: str = field(default="unknown", init=False)
    _run_id: str = field(default="unknown", init=False)
    _probe: bool = field(default=False, init=False)
    _run_span: telemetry.SpanScope | None = field(default=None, init=False, repr=False)
    _round_spans: dict[int, telemetry.SpanScope] = field(default_factory=dict, repr=False)

    # --- writing ----------------------------------------------------------

    @property
    def run_id(self) -> str:
        """The run this reporter speaks for, cached at `run_started`."""
        return self._run_id

    def _color(self) -> bool:
        return termstyle.wants_color(self.stream)

    def _emit(self, line: str) -> None:
        """One line, flushed.

        Flushed because stderr is block-buffered when it is a pipe rather
        than a terminal -- which is precisely the case that motivated this
        module, an agent reading the runner's output through a pipe. Without
        the flush the whole point is defeated exactly where it is needed.

        Never raises. A closed or broken stream is a reason to stop
        reporting progress, not a reason to lose a round of review that has
        already cost several minutes of somebody's CLI quota.
        """
        if not self.enabled:
            return
        try:
            with self._lock:
                self.stream.write(line + "\n")
                self.stream.flush()
        except (OSError, ValueError):
            self.enabled = False

    def note(self, text: str) -> None:
        self._emit(f"afriend: {text}")

    def watch_command(self, run_id: str, root: Path | None) -> None:
        command = ["afriend", "status", run_id, "--watch", "--details"]
        if root is not None:
            command.extend(["--out", str(root)])
        if all(part.isprintable() for part in command):
            joined = shlex.join(command)
            if self._color():
                self._emit("")
                self._emit(
                    f"  {termstyle.dim('watch:', enabled=True)} "
                    f"{termstyle.paint(joined, termstyle.BLUE, enabled=True)}"
                )
            else:
                self.note(f"watch in another terminal: {joined}")

    def resolved_roster(
        self,
        specs: list[FriendSpec],
        *,
        codex_user_config_may_apply: bool = False,
        qualification: Qualification | None = None,
    ) -> None:
        """Name the model requested for this invocation's actual roster.

        This is intentionally human-only progress, not a lifecycle event:
        selection provenance is recorded in the round audit and can contain
        configuration details that the compact event stream deliberately
        does not duplicate. A CLI default is not an observed backend model;
        under the default external-tools-denied policy Codex receives
        ``--ignore-user-config``. An explicitly allowed Codex invocation may
        instead use user configuration, so it is not described as a built-in
        CLI default.
        """
        if self._roster_announced or not specs:
            return
        self._roster_announced = True
        if self._color():
            self._emit("")
            self._emit(termstyle.heading("◆ Friends ready", enabled=True))
            for spec in specs:
                source = _MODEL_SOURCE_LABELS[spec.model_source]
                if spec.model is None:
                    display = _PROVIDER_DISPLAY_NAMES.get(spec.cli, spec.cli.title())
                    model = f"{display} default"
                else:
                    model = spec.model
                self._emit(
                    f"  {termstyle.paint('●', termstyle.MINT, enabled=True)} "
                    f"{termstyle.bold(spec.name, enabled=True)} "
                    f"{termstyle.dim(f'({spec.cli}) · {model} [{source}]', enabled=True)}"
                )
            if qualification is not None:
                state = (
                    termstyle.paint("qualified", termstyle.MINT, enabled=True)
                    if qualification.qualified
                    else termstyle.paint("not qualified", termstyle.AMBER, enabled=True)
                )
                fams = ", ".join(qualification.provider_families) or "none"
                self._emit(
                    f"  {termstyle.dim('qualification:', enabled=True)} "
                    f"{qualification.policy} ({state}) · {termstyle.dim(fams, enabled=True)}"
                )
            return
        self._emit("afriend: friends ready:")
        for spec in specs:
            source = _MODEL_SOURCE_LABELS[spec.model_source]
            if spec.model is None:
                if spec.cli == "codex" and codex_user_config_may_apply:
                    model = (
                        "Codex CLI selection (no --model passed; user configuration may apply; "
                        "exact model not verified)"
                    )
                else:
                    display = _PROVIDER_DISPLAY_NAMES.get(spec.cli, spec.cli.title())
                    model = f"{display} CLI default (no --model passed; exact model not verified)"
            else:
                model = spec.model
            self._emit(f"afriend:   {spec.name} ({spec.cli}) -- model: {model} [{source}]")
        if qualification is not None:
            state = "qualified" if qualification.qualified else "not qualified"
            self._emit(
                f"afriend: qualification policy: {qualification.policy} ({state}); "
                f"provider families: {', '.join(qualification.provider_families) or 'none'}"
            )

    def token_estimates(self, estimates: list[Estimate]) -> None:
        """Predicted token usage per friend, then the total (#7).

        Human-only progress, like the roster above it: informational, never
        a lifecycle event, and never a question.
        """
        if not estimates:
            return
        self._emit("afriend: token estimate (informational, from past runs):")
        for result in estimates:
            self._emit(f"afriend:   {result.name}: {describe(result)}")
        self._emit(f"afriend:   {total_line(estimates)}")

    def _event(self, event_type: str, payload: dict[str, object]) -> None:
        """Best-effort telemetry that cannot change review execution."""
        writer = self.event_writer
        if writer is None:
            return
        try:
            writer.append(EventRecord.create(event_type, payload, run_id=writer.run_id))
        except Exception:
            # Events are observational. A full disk, a malformed runtime
            # projection, or a host-provided writer failure must not turn a
            # successful review into a failed one. Disable this writer after
            # its first failure rather than repeatedly perturbing dispatch.
            with self._lock:
                if self.event_writer is writer:
                    self.event_writer = None

    def run_started(
        self,
        mode: str,
        profile: str,
        scope: str,
        *,
        repository_scope_mode: str | None = None,
        required: bool = False,
    ) -> None:
        self._run_mode = mode
        self._run_profile = profile
        self._probe = telemetry.is_probe()
        run_id = self.event_writer.run_id if self.event_writer is not None else "unknown"
        self._run_id = run_id
        self._run_span = telemetry.SpanScope(
            "afriend.run", run_id=run_id, mode=mode, profile=profile, scope=scope
        )
        telemetry.record_run_started(
            run_id, mode=mode, profile=profile, scope=scope, probe=self._probe
        )
        payload: dict[str, object] = {
            "mode": mode,
            "profile": profile,
            "scope": scope,
            "status": "started",
        }
        if repository_scope_mode is not None:
            payload["repository_scope_mode"] = repository_scope_mode
        if not required:
            self._event("run_started", payload)
            return
        writer = self.event_writer
        if writer is None:
            raise UsageError("cannot persist the initial lifecycle event")
        try:
            writer.append(EventRecord.create("run_started", payload, run_id=writer.run_id))
        except Exception as exc:
            raise UsageError(f"cannot persist the initial lifecycle event: {exc}") from exc

    def run_finished(
        self,
        status: str,
        next_action: str,
        *,
        duration_s: float,
        summary: telemetry.RunSummary | None = None,
    ) -> None:
        """Persist the one terminal record for this invocation."""
        with self._lock:
            if self._terminal_event_written:
                return
            self._terminal_event_written = True
        self._event(
            "run_finished",
            {"status": status, "next_action": next_action, "duration_s": duration_s},
        )
        telemetry.record_run_finished(
            self._run_id,
            mode=self._run_mode,
            profile=self._run_profile,
            status=status,
            next_action=next_action,
            duration_s=duration_s,
            probe=self._probe,
            summary=summary,
        )
        if self._run_span is not None:
            self._run_span.close(status=status, next_action=next_action, duration_s=duration_s)
            self._run_span = None
        if self._color():
            self._emit("")
            badge = termstyle.status_badge(status, enabled=True)
            self._emit(
                f"{termstyle.paint('◆ Run', termstyle.BLUE, enabled=True, bold=True)} {badge}  "
                f"{termstyle.dim(f'({format_duration(duration_s)})', enabled=True)}  "
                f"{termstyle.dim('next:', enabled=True)} {termstyle.bold(next_action, enabled=True)}"
            )
            return
        self._emit(f"afriend: run {status} -- next action: {next_action}")

    # --- round lifecycle --------------------------------------------------

    def round_started(self, round_no: int, kind: str, names: list[str]) -> None:
        self._phase = "judging" if kind == "judging" else "reviewing"
        self._round_spans[round_no] = telemetry.SpanScope(
            "afriend.round", round=round_no, kind=kind, friends=len(names)
        )
        for name in names:
            self._event("friend_activity", {"friend": name, "round": round_no, "status": "waiting"})
        friends = ", ".join(names)
        if self._color():
            self._emit("")
            self._emit(
                f"{termstyle.heading(f'◆ Round {round_no} ({kind})', enabled=True)}  "
                f"{termstyle.dim(f'{len(names)} friends · {friends}', enabled=True)}"
            )
        else:
            self._emit(f"afriend: round {round_no} ({kind}): {len(names)} friends -- {friends}")
        self._start_heartbeat()

    def round_finished(self, round_no: int, summary: str, *, status: str = "completed") -> None:
        self._stop_heartbeat()
        round_span = self._round_spans.pop(round_no, None)
        if round_span is not None:
            round_span.close(status=status)
        if self._color():
            self._emit(
                f"  {termstyle.paint(f'Round {round_no} done', termstyle.BLUE, enabled=True, bold=True)}"
                f"  {termstyle.dim(summary, enabled=True)}"
            )
        else:
            self._emit(f"afriend: round {round_no} done -- {summary}")
        self._event("round_finished", {"round": round_no, "status": status})
        telemetry.record_round_finished(
            self._run_id, round_no=round_no, kind=self._phase, status=status
        )

    # --- friend lifecycle -------------------------------------------------

    def round_span(self, round_no: int) -> Any | None:
        """The open span for `round_no`, for a worker to open its dispatch under."""
        return self._round_spans.get(round_no)

    def friend_dispatched(
        self,
        name: str,
        timeout_s: int,
        *,
        provider: str = "unknown",
        lens: str = "unknown",
        round_no: int = 1,
    ) -> None:
        # Show only built-in role labels. Free-form lenses stay private.
        role = {"lens": lens} if lens in _PUBLIC_ROLES else {}
        with self._lock:
            self._in_flight[name] = _InFlight(
                started=time.monotonic(),
                timeout_s=timeout_s,
                provider=provider,
                lens=_LIFECYCLE_LENS,
                round_no=round_no,
            )
        self._event(
            "friend_activity",
            {
                "friend": name,
                "provider": provider,
                "round": round_no,
                "status": self._phase,
                **role,
            },
        )

    def friend_finished(self, name: str, outcome: str, *, succeeded: bool = True) -> None:
        with self._lock:
            record = self._in_flight.pop(name, None)
        elapsed_s = time.monotonic() - record.started if record else 0.0
        elapsed = format_duration(elapsed_s) if record else "?"
        if self._color():
            icon = (
                termstyle.paint("✓", termstyle.MINT, enabled=True, bold=True)
                if succeeded
                else termstyle.paint("✗", termstyle.PINK, enabled=True, bold=True)
            )
            body = outcome if succeeded else termstyle.paint(outcome, termstyle.PINK, enabled=True)
            self._emit(
                f"  {icon} {termstyle.bold(name, enabled=True)} {body} "
                f"{termstyle.dim(f'({elapsed})', enabled=True)}"
            )
        else:
            self._emit(f"afriend:   {name} {outcome} in {elapsed}")
        self._event(
            "friend_finished" if succeeded else "friend_failed",
            {
                "friend": name,
                "provider": record.provider if record else "unknown",
                "lens": record.lens if record else "unknown",
                "round": record.round_no if record else 1,
                "duration_s": elapsed_s,
                "status": "succeeded" if succeeded else "failed",
                # Per-worker, so a host reading the stream is told what this
                # worker's outcome means for it rather than inferring that
                # from the single run-level event at the end. A worker that
                # answered is evidence to read; one that failed is the only
                # thing a retry could change, since the run continues around
                # it either way.
                "next_action": "inspect_report" if succeeded else "retry",
            },
        )

    def friend_forgotten(self, name: str) -> None:
        """Drop a friend without reporting an outcome.

        For the case where the round is being torn down around it -- a
        deliberate AfError stop. Leaving it in the in-flight set would have
        the heartbeat keep naming a friend nobody is waiting for any more,
        which is worse than saying nothing: it describes a stall that is not
        happening while the real error scrolls past.
        """
        with self._lock:
            self._in_flight.pop(name, None)

    # --- heartbeat --------------------------------------------------------

    def _start_heartbeat(self) -> None:
        if not self.enabled or self._beat is not None:
            return
        self._stop.clear()
        # A daemon thread because it must never be the reason the process
        # stays alive. Its only job is describing work someone else is
        # doing; if that work is gone, so is the reason to report on it.
        self._beat = threading.Thread(target=self._heartbeat_loop, daemon=True, name="af-progress")
        self._beat.start()

    def _stop_heartbeat(self) -> None:
        self._stop.set()
        beat, self._beat = self._beat, None
        if beat is not None:
            beat.join(timeout=_TICK_S * 4)

    def _heartbeat_loop(self) -> None:
        # The tick is a responsiveness floor, not a second interval: it
        # bounds how long the thread lingers after a round ends. Capped at
        # the interval so a reporter asked for a shorter one actually gets
        # it -- otherwise any interval below the tick silently becomes the
        # tick, which is the kind of quietly-ignored setting that only
        # surfaces as a test that mysteriously has to sleep.
        tick = min(_TICK_S, self.heartbeat_s)
        last = time.monotonic()
        while not self._stop.wait(tick):
            now = time.monotonic()
            if now - last < self.heartbeat_s:
                continue
            last = now
            for line in self._waiting_lines(now):
                self._emit(line)

    def _waiting_lines(self, now: float) -> list[str]:
        """One line per outstanding friend, longest wait first.

        Named individually rather than counted. "2 friends still running"
        does not tell you which one to look at, and with a round-robin lens
        assignment the name is also the lens -- so the line says what is
        slow and what it was asked to do at the same time.
        """
        with self._lock:
            outstanding = sorted(self._in_flight.items(), key=lambda kv: kv[1].started)
        if self._color():
            return [
                termstyle.dim(
                    f"  ⋯ waiting on {name} "
                    f"({format_duration(now - rec.started)} / {format_duration(rec.timeout_s)})",
                    enabled=True,
                )
                for name, rec in outstanding
            ]
        return [
            f"afriend:   still waiting: {name} "
            f"({format_duration(now - rec.started)} elapsed, "
            f"{format_duration(rec.timeout_s)} timeout)"
            for name, rec in outstanding
        ]

    # --- teardown ---------------------------------------------------------

    def close(self) -> None:
        """Stop the heartbeat. Safe to call more than once, and safe to call
        on a reporter whose round never started."""
        self._stop_heartbeat()
        # A reporter closed with spans still open belongs to a run that
        # stopped without reaching `run_finished` (a signal, a crash).
        for span in self._round_spans.values():
            span.close(status="interrupted")
        self._round_spans.clear()
        if self._run_span is not None:
            self._run_span.close(status="interrupted")
            self._run_span = None


def disabled() -> Progress:
    """A reporter that says nothing.

    Returned rather than `None` so every call site stays unconditional --
    see the class docstring.
    """
    return Progress(enabled=False)
