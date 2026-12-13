"""Client for the firmware's Zephyr shell.

Commands are framed with a sync token: after the command the client sends
``fixture sync <n>`` and waits for ``sync <n>``. Everything received in
between is the command's output. This is robust against log lines and
prompt redraws that the shell may print at any time. Without the fixture
(a physical board) the client falls back to waiting for the prompt.
"""

from __future__ import annotations

import itertools
import re
import time
from dataclasses import dataclass, field

from .transport import StreamTransport

LOG_LINE = re.compile(r"^\[\d{2}:\d{2}:\d{2}\.\d{3},\d{3}\]\s+<(err|wrn|inf|dbg)>")


@dataclass
class ShellReply:
    command: str
    lines: list[str]
    log_lines: list[str] = field(default_factory=list)
    latency_s: float = 0.0

    @property
    def text(self) -> str:
        return "\n".join(self.lines)

    def is_error(self) -> bool:
        return any(
            ln.startswith(("refused", "not a number", "still active", "busy"))
            or "command not found" in ln
            or ln.startswith(("wrong parameter count", "n must be", "out of range"))
            for ln in self.lines
        )


def clean_lines(text: str, prompt: str) -> tuple[list[str], list[str]]:
    """Split raw console text into (output lines, log lines)."""
    out, logs = [], []
    for raw in text.replace("\r", "\n").split("\n"):
        ln = raw
        while ln.startswith(prompt):
            ln = ln[len(prompt):]
        ln = ln.strip()
        if not ln:
            continue
        if LOG_LINE.match(ln):
            logs.append(ln)
            continue
        out.append(ln)
    return out, logs


class ShellClient:
    def __init__(self, transport: StreamTransport, prompt: str = "eol:~$ ",
                 use_sync: bool = True) -> None:
        self.t = transport
        self.prompt = prompt
        self.use_sync = use_sync
        self._tokens = itertools.count(1)
        self.history: list[ShellReply] = []

    def command(self, cmd: str, timeout: float = 3.0) -> ShellReply:
        start = self.t.position
        t0 = time.monotonic()
        if self.use_sync:
            tok = next(self._tokens)
            self.t.write(f"{cmd}\nfixture sync {tok}\n".encode())
            m = self.t.wait_for(rf"(?m)^(?:{re.escape(self.prompt)})*sync {tok}\r?$", start,
                                timeout)
            raw = self.t.text(start)[: m.start()]
        else:
            self.t.write(f"{cmd}\n".encode())
            m = self.t.wait_for(re.escape(self.prompt) + r"$", start, timeout)
            raw = self.t.text(start)[: m.start()]
        latency = time.monotonic() - t0
        lines, logs = clean_lines(raw, self.prompt)
        reply = ShellReply(cmd, lines, logs, latency)
        self.history.append(reply)
        return reply
