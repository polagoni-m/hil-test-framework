"""Driver for the motor-controller firmware (device under test).

Talks to the firmware's ``motor`` shell commands and, on native_sim, to the
station's ``fixture`` commands (plant ground truth, load, capture). The
CAN side lives in :mod:`hilstation.dut.canlink`.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .shell import ShellClient, ShellReply
from .transport import ProcessTransport, StreamTransport

BANNER_RE = re.compile(r"motor-controller-firmware (\S+) on (\S+) \(([^)]*)\)")
CAL_RE = re.compile(r"current-sense offset calibrated, state (\w+), VM ([\d.]+) V")
READY_RE = re.compile(r"ready: type 'motor' for commands")
KV_RE = re.compile(r"(\w+)=([-+\w.]+)")

CTRL_PERIOD_S = 1.0e-4  # current-loop tick of the firmware (CONFIG_MOTOR_CTRL_PERIOD_US)

CAPTURE_FIELDS = (
    "tick", "mode", "faults", "i_ref", "i_hat", "i_bus", "duty", "w_ref", "omega", "vm",
    "rpm_true", "i_true",
)


class DutError(RuntimeError):
    pass


@dataclass
class BootInfo:
    version: str
    board: str
    backend: str
    cal_state: str | None
    cal_vm: float | None
    boot_s: float  # host wall time from launch to the "ready" line


def parse_status(lines: list[str]) -> dict:
    """Parse ``motor status`` output into a dict of numbers/strings."""
    kv = {}
    for ln in lines:
        if ":" not in ln:
            continue
        key, _, val = ln.partition(":")
        kv[key.strip()] = val.strip()
    if "state" not in kv:
        raise DutError(f"unexpected 'motor status' output: {lines}")
    out: dict = {"state": kv["state"], "mode": kv.get("mode", "")}
    out["setpoint"] = float(kv.get("setpoint", "nan"))
    m = re.match(r"([-\d.]+) rpm", kv.get("speed", ""))
    out["speed_rpm"] = float(m.group(1)) if m else float("nan")
    m = re.match(r"ref ([-\d.]+) A, est ([-\d.]+) A, bus ([-\d.]+) A", kv.get("current", ""))
    if m:
        out["i_ref"], out["i_hat"], out["i_bus"] = (float(g) for g in m.groups())
    m = re.match(r"([-\d.]+) V, duty ([-\d.]+)", kv.get("supply", ""))
    if m:
        out["vm"], out["duty"] = float(m.group(1)), float(m.group(2))
    m = re.match(r"0x([0-9a-fA-F]+) \(([^)]*)\), trips (\d+)", kv.get("faults", ""))
    if m:
        out["faults"] = int(m.group(1), 16)
        out["fault_names"] = m.group(2)
        out["trips"] = int(m.group(3))
    m = re.match(r"(\d+) ticks, (\d+) overruns", kv.get("loop", ""))
    if m:
        out["ticks"], out["overruns"] = int(m.group(1)), int(m.group(2))
    return out


def parse_kv_line(line: str, prefix: str) -> dict:
    if not line.startswith(prefix):
        raise DutError(f"expected '{prefix} ...', got {line!r}")
    out = {}
    for k, v in KV_RE.findall(line):
        try:
            out[k] = float(v)
        except ValueError:
            out[k] = v
    return out


def parse_capture(lines: list[str]) -> np.ndarray:
    """Parse ``fixture dump`` output into a structured array."""
    rows = []
    for ln in lines:
        if ln.startswith("cap,"):
            parts = ln.split(",")[1:]
            if len(parts) != len(CAPTURE_FIELDS):
                raise DutError(f"bad capture line {ln!r}")
            rows.append(tuple(float(p) for p in parts))
    if not any(ln.startswith("cap_end") for ln in lines):
        raise DutError("capture dump incomplete (no cap_end)")
    dtype = [(f, "f8") for f in CAPTURE_FIELDS]
    return np.array(rows, dtype=dtype)


class MotorControllerDut:
    def __init__(self, transport: StreamTransport, has_fixture: bool = True,
                 prompt: str = "eol:~$ ") -> None:
        self.transport = transport
        self.has_fixture = has_fixture
        self.shell = ShellClient(transport, prompt=prompt, use_sync=has_fixture)
        self.boot: BootInfo | None = None
        self._t_launch = time.monotonic()

    # -- launch ----------------------------------------------------------
    @classmethod
    def launch_native_sim(cls, exe: str | Path, can_if: str | None = None,
                          vm: float | None = None, params: dict | None = None,
                          extra_args: list[str] | None = None,
                          flash_in_ram: bool = True) -> "MotorControllerDut":
        argv = [str(exe), "-uart_stdinout"]
        if flash_in_ram:
            # the firmware's flash simulator (UDS slot 2) otherwise maps
            # ./flash.bin, which parallel stations would share
            argv.append("-flash_in_ram")
        if can_if:
            argv.append(f"-can-if={can_if}")
        if vm is not None:
            argv.append(f"-eol_vm={vm:.4f}")
        for key, val in (params or {}).items():
            argv.append(f"-eol_{key}={val}")
        argv += extra_args or []
        dut = cls(ProcessTransport(argv), has_fixture=True)
        return dut

    def wait_boot(self, timeout: float = 10.0) -> BootInfo:
        m_ready = self.transport.wait_for(READY_RE, 0, timeout)
        boot_s = time.monotonic() - self._t_launch
        text = self.transport.text(0, None)[: m_ready.end() + 1]
        mb = BANNER_RE.search(text)
        if not mb:
            raise DutError("no firmware banner before 'ready'")
        mc = CAL_RE.search(text)
        self.boot = BootInfo(
            version=mb.group(1),
            board=mb.group(2),
            backend=mb.group(3),
            cal_state=mc.group(1) if mc else None,
            cal_vm=float(mc.group(2)) if mc else None,
            boot_s=boot_s,
        )
        return self.boot

    def close(self) -> None:
        self.transport.close()

    # -- shell helpers ---------------------------------------------------
    def cmd(self, command: str, timeout: float = 3.0, check: bool = True) -> ShellReply:
        reply = self.shell.command(command, timeout=timeout)
        if check and reply.is_error():
            raise DutError(f"{command!r} -> {reply.text}")
        return reply

    # -- motor commands ----------------------------------------------------
    def status(self) -> dict:
        return parse_status(self.cmd("motor status").lines)

    def set_speed(self, rpm: float) -> None:
        self.cmd(f"motor set speed {rpm:.3f}")

    def set_current(self, amps: float) -> None:
        self.cmd(f"motor set current {amps:.4f}")

    def set_duty(self, duty: float) -> None:
        self.cmd(f"motor set duty {duty:.4f}")

    def stop(self) -> None:
        self.cmd("motor stop")

    def brake(self) -> None:
        self.cmd("motor brake")

    def clear_faults(self) -> int:
        """Clear latched faults; returns the bits still active (0 = cleared)."""
        reply = self.cmd("motor fault clear", check=False)
        m = re.search(r"still active: 0x([0-9a-fA-F]+)", reply.text)
        return int(m.group(1), 16) if m else 0

    def can_stats(self) -> dict:
        line = self.cmd("motor can").text
        nums = [int(x) for x in re.findall(r"(\d+)", line)]
        keys = ("rx_ok", "rx_rejected", "rx_stale", "rx_refused", "tx_ok", "tx_err")
        if len(nums) != len(keys):
            raise DutError(f"unexpected 'motor can' output: {line!r}")
        return dict(zip(keys, nums))

    def uds_status(self) -> dict:
        """Parse ``motor uds``: diagnostic session and server counters."""
        text = self.cmd("motor uds").text
        m = re.search(r"session 0x([0-9a-fA-F]+), (locked|unlocked), slot2 state (\d+) len (\d+) "
                      r"crc 0x([0-9a-fA-F]+), BS (\d+) STmin 0x([0-9a-fA-F]+)", text)
        n = re.search(r"req (\d+), pos (\d+), neg (\d+), pending (\d+), s3 timeouts (\d+), "
                      r"isotp err rx (\d+) tx (\d+)", text)
        if not m or not n:
            raise DutError(f"unexpected 'motor uds' output: {text!r}")
        return {
            "session": int(m.group(1), 16), "unlocked": m.group(2) == "unlocked",
            "slot_state": int(m.group(3)), "slot_len": int(m.group(4)),
            "slot_crc": int(m.group(5), 16), "bs": int(m.group(6)),
            "stmin": int(m.group(7), 16),
            **dict(zip(("req", "pos", "neg", "pending", "s3_timeouts", "isotp_rx_err",
                        "isotp_tx_err"), (int(g) for g in n.groups()))),
        }

    # -- fixture (native_sim only) --------------------------------------
    def _need_fixture(self) -> None:
        if not self.has_fixture:
            raise DutError("fixture commands need the native_sim station firmware")

    def truth(self) -> dict:
        self._need_fixture()
        return parse_kv_line(self.cmd("fixture truth").lines[-1], "truth")

    def plant_params(self) -> dict:
        self._need_fixture()
        return parse_kv_line(self.cmd("fixture params").lines[-1], "params")

    def fixture_vm(self, volts: float) -> None:
        self._need_fixture()
        self.cmd(f"fixture vm {volts:.4f}")

    def fixture_load(self, nm: float) -> None:
        self._need_fixture()
        self.cmd(f"fixture load {nm:.6f}")

    def fixture_lock(self, locked: bool) -> None:
        self._need_fixture()
        self.cmd(f"fixture lock {1 if locked else 0}")

    def sim_time(self) -> float:
        return float(self.truth()["t"])

    def wait_sim(self, seconds: float, poll_s: float = 0.02, timeout: float | None = None) -> float:
        """Wait until the DUT's simulated clock advanced by ``seconds``.

        native_sim does not run at exactly wall-clock speed, so waits that
        matter to the DUT are expressed in its own time base.
        """
        t0 = self.sim_time()
        limit = timeout if timeout is not None else 10.0 + 5.0 * seconds
        deadline = time.monotonic() + limit
        while True:
            t = self.sim_time()
            if t - t0 >= seconds:
                return t
            if time.monotonic() > deadline:
                raise DutError(f"simulated clock stuck at {t:.4f} s")
            time.sleep(poll_s)

    def capture_start(self, n: int, decimation: int = 1) -> None:
        self._need_fixture()
        self.cmd(f"fixture capture {n} {decimation}")

    def capture_read(self, timeout: float = 15.0) -> np.ndarray:
        deadline = time.monotonic() + timeout
        while True:
            reply = self.cmd("fixture dump", timeout=10.0, check=False)
            if not any(ln.startswith("busy") for ln in reply.lines):
                return parse_capture(reply.lines)
            if time.monotonic() > deadline:
                raise DutError(f"capture did not finish: {reply.text}")
            time.sleep(0.05)
