"""The notices in the extensions for Pi, oh-my-pi and OpenCode, run in Node against a stand-in host."""

import functools
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from chat_support import local
import pytest

from afriend.chat import hostid, setup
from afriend.chat.rooms import host_key

HOSTS = ("pi", "omp", "opencode")
LINE = "afriend: 1 unread from 🎶 lark · codex"

# Runs one moment the way each host does and prints what would reach the model.
DRIVER = """
import extension from "./extension.ts"
const [host, session, moment] = process.argv.slice(2)
const handlers = {}, sent = []
const on = (name, handler) => { handlers[name] = handler }
const ctx = { sessionManager: { getSessionId: () => session } }
if (host === "opencode") {
  await extension.setup({
    tool: { transform: async () => {} },
    session: { hook: async (name, handler) => on(name, handler), synthetic: async (m) => sent.push(m) },
  })
  const messages = []
  if (moment === "stop") await handlers["experimental.idle"]({ sessionID: session, background: [] })
  else await handlers["experimental.step"]({ sessionID: session, first: moment === "prompt", messages })
  console.log(JSON.stringify([...messages, ...sent]))
} else {
  extension({ on, registerTool() {} })
  const earlier = { type: "custom", customType: "theirs" }
  const result = moment === "prompt" ? await handlers.before_agent_start({}, ctx)
    : host === "omp" ? await handlers[moment === "stop" ? "session_stop" : "tool_result"]({}, ctx)
    : moment === "stop" ? await handlers.agent_before_settle({ entries: [earlier] }, ctx)
    : await handlers.turn_end({ outcome: "completed", toolResults: [{}], entries: [earlier] }, ctx)
  console.log(JSON.stringify(result ? [result] : []))
}
"""


def _node_runs_typescript():
    node = shutil.which("node")
    if node is None:
        return False
    probe = subprocess.run(
        [node, "-p", "Boolean(process.features.typescript)"], capture_output=True, text=True
    )
    return probe.stdout.strip() == "true"


needs_node = pytest.mark.skipif(
    not _node_runs_typescript(), reason="needs a node that runs TypeScript"
)


@pytest.fixture(params=HOSTS)
def host(request):
    return request.param


@pytest.fixture
def moment(tmp_path, host):
    exe = tmp_path / "afriend"
    exe.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m afriend "$@"\n')
    exe.chmod(0o755)
    stub = tmp_path / "node_modules/@earendil-works/pi-ai"
    stub.mkdir(parents=True)
    (stub / "package.json").write_text('{"type":"module","main":"index.js"}')
    (stub / "index.js").write_text("export const Type = new Proxy({}, { get: () => () => ({}) })")
    (tmp_path / "driver.mjs").write_text(DRIVER)
    source = setup.render(host, exe).decode()

    def run(name, session="thread", source=source):
        (tmp_path / "extension.ts").write_text(source, encoding="utf-8")
        done = subprocess.run(
            [shutil.which("node"), str(tmp_path / "driver.mjs"), host, session, name],
            env=dict(
                os.environ,
                XDG_STATE_HOME=str(tmp_path / "state"),
                PYTHONPATH=str(Path(__file__).resolve().parents[1] / "src"),
            ),
            capture_output=True,
            encoding="utf-8",
            check=True,
            timeout=30,
        )
        return json.loads(done.stdout)

    return run


@pytest.fixture
def peer(tmp_path, host):
    """Another agent in the same room as the conversation the extension runs in."""
    now = int(time.time())  # The extension's own process reads the real clock.
    local(tmp_path, "thread", host)("join", room="r", name="asker", now=now)
    call = local(tmp_path, "theirs", "codex")
    call("join", room="r", name="lark", now=now)
    return functools.partial(call, now=now)


def _text(host, moment, found):
    """The line, after checking that it travels in the field this host reads."""
    [item] = found
    if host == "opencode":
        return item["text"]
    if moment == "prompt":
        assert item["message"]["customType"] == "afriend"
        return item["message"]["content"]
    if host == "omp":
        assert item.get("continue", False) is (moment == "stop")
        return item["additionalContext"]
    theirs, ours = item["entries"]
    assert theirs["customType"] == "theirs" and ours["type"] == "custom_message"
    assert item.get("continue", False) is (moment == "stop")
    return ours["content"]


@needs_node
@pytest.mark.posix_only(reason="POSIX extension")
def test_mail_reaches_the_model_once_and_holds_the_turn_once(host, moment, peer):
    moment("prompt")  # Tells it that lark joined.
    assert moment("step") == moment("stop") == []
    peer("send", to=["@" + host], body="private")
    assert moment("step", session="another") == []
    assert _text(host, "step", moment("step")) == LINE
    assert moment("step") == []
    assert _text(host, "stop", moment("stop")).startswith(LINE)
    assert moment("stop") == moment("prompt") == []


@needs_node
@pytest.mark.posix_only(reason="POSIX extension")
def test_the_next_prompt_carries_what_waited_for_it(host, moment, peer):
    peer("send", to=["@" + host], body="private", fyi=True)
    assert _text(host, "prompt", moment("prompt")).startswith(LINE)


@needs_node
@pytest.mark.posix_only(reason="POSIX extension")
def test_a_missing_afriend_never_breaks_a_turn(host, moment, tmp_path):
    gone = setup.render(host, tmp_path / "gone/afriend").decode()
    assert moment("step", source=gone) == moment("stop", source=gone) == []


@pytest.mark.parametrize(
    "env,host,conversation",
    [
        ({"PI_CODING_AGENT": "true", "PI_SESSION_ID": "a"}, "pi", "a"),
        ({"OMPCODE": "1", "CLAUDECODE": "1", "PI_SESSION_ID": "a"}, "omp", "a"),
        ({"OPENCODE_SESSION_ID": "ses_a"}, "opencode", "ses_a"),
        # One inside the other: which of them the ID belongs to is unknown.
        ({"PI_CODING_AGENT": "true", "OMPCODE": "1", "PI_SESSION_ID": "a"}, "omp", None),
        ({"CODEX_THREAD_ID": "b", "PI_CODING_AGENT": "true", "PI_SESSION_ID": "a"}, "codex", None),
        ({"PI_CODING_AGENT": "true", "PI_SESSION_ID": ""}, "pi", None),
    ],
)
def test_each_host_is_known_by_its_own_session_id(env, host, conversation):
    expected = host_key(host, conversation) if conversation else None
    assert hostid.identify(env) == (host, expected)
