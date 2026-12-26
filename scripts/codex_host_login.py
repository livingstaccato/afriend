"""Lend the host's Codex login to an eval container without its refresh token.

Used by `run_codex_skill_eval.py run --host-login`.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Mapping
from dataclasses import dataclass, field
import json
from pathlib import Path
import time

# Saves the login from stdin, then runs the command given as arguments. With no
# volume mounted, CODEX_HOME is on the container's own tmpfs.
BORROWED_PROBE_SCRIPT = """set -eu
umask 077
mkdir -p "$CODEX_HOME"
cat > "$CODEX_HOME/auth.json"
exec "$@" </dev/null
"""


class HostLoginError(Exception):
    """The host's login cannot be borrowed, for a reason worded so a user can act on it."""


@dataclass(frozen=True)
class BorrowedLogin:
    """The host's Codex login, reduced to what a run needs."""

    auth_json: bytes = field(repr=False)
    access_token: str = field(repr=False)

    def redact(self, data: bytes) -> bytes:
        return data.replace(self.access_token.encode(), b"[access token]")


def _token_expiry(token: str) -> float:
    payload = token.split(".")[1]
    claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    return float(claims["exp"])


def borrow_login(env: Mapping[str, str], needed_s: float) -> BorrowedLogin:
    """Read the host's ChatGPT login and keep only its short-lived access token.

    The refresh token stays behind: it can be spent once, so a container that
    renewed the login could sign the host's own Codex sessions out.
    """
    home = env.get("CODEX_HOME") or str(Path(env.get("HOME") or Path.home()) / ".codex")
    path = Path(home) / "auth.json"
    renew = "open Codex on this machine once to renew it, then try again"
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        token = saved["tokens"]["access_token"]
        account = saved["tokens"]["account_id"]
        expiry = _token_expiry(token)
    except OSError as exc:
        raise HostLoginError(f"--host-login cannot read {path} ({exc.strerror})") from None
    except (ValueError, KeyError, TypeError, IndexError, AttributeError, binascii.Error):
        # `from None`: the cause can quote the file.
        raise HostLoginError(f"--host-login needs a ChatGPT login in {path}") from None
    if expiry - time.time() < needed_s:
        raise HostLoginError(f"the Codex access token in {path} expires too soon; {renew}")
    auth = {
        "auth_mode": "chatgpt",
        "OPENAI_API_KEY": None,
        # Codex reads the account from the ID token. The access token carries the
        # same claims, so the ID token stays on the host as well.
        "tokens": {
            "id_token": token,
            "access_token": token,
            "refresh_token": "",
            "account_id": account,
        },
        "last_refresh": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    return BorrowedLogin(json.dumps(auth).encode(), token)
