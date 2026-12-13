"""Shell framing and output parsing, with a scripted fake console."""

import re
import threading

import numpy as np
import pytest

from hilstation.dut.motor_dut import (
    DutError,
    MotorControllerDut,
    parse_capture,
    parse_kv_line,
    parse_status,
)
from hilstation.dut.shell import ShellClient, clean_lines
from hilstation.dut.transport import SerialTransport, StreamTransport

STATUS = """state    : running
mode     : speed
setpoint : 120.000
speed    : 119.8 rpm (output)
current  : ref 0.161 A, est 0.159 A, bus 0.094 A
supply   : 12.00 V, duty 0.587
position : 1.234 rev
faults   : 0x00 (NONE), trips 0
loop     : 9300 ticks, 0 overruns"""


class FakeConsole(StreamTransport):
    """Answers like the firmware: prompt 'eol:~$ ', no echo, optional
    asynchronous log line injected before the reply."""

    def __init__(self, replies, inject_log=False):
        super().__init__()
        self.replies = replies
        self.inject_log = inject_log
        self.sent = []
        self._feed(b"motor-controller-firmware 0.1.0 on native_sim/native (native_sim plant model)\n"
                   b"current-sense offset calibrated, state ready, VM 12.00 V\n"
                   b"ready: type 'motor' for commands\neol:~$ ")

    def write(self, data):
        for line in data.decode().splitlines():
            self.sent.append(line)
            out = ""
            if self.inject_log:
                out += "[00:00:01.000,000] <wrn> can_if: something\r\neol:~$ "
            m = re.match(r"fixture sync (\d+)", line)
            if m:
                out += f"\r\nsync {m.group(1)}\r\neol:~$ "
            else:
                out += "\r\n" + self.replies.get(line, f"{line}: command not found") \
                    .replace("\n", "\r\n") + "\r\neol:~$ "
            threading.Timer(0.001, self._feed, args=(out.encode(),)).start()

    def close(self):
        self._mark_closed()


def test_clean_lines_strips_prompts_and_logs():
    text = "eol:~$ \r\nstate : ready\r\n[00:00:00.025,610] <inf> can_if: CAN node 1\r\neol:~$ ok\r\n"
    lines, logs = clean_lines(text, "eol:~$ ")
    assert lines == ["state : ready", "ok"]
    assert logs == ["[00:00:00.025,610] <inf> can_if: CAN node 1"]


@pytest.mark.parametrize("inject_log", [False, True])
def test_shell_sync_framing(inject_log):
    con = FakeConsole({"motor status": STATUS}, inject_log=inject_log)
    sh = ShellClient(con)
    r = sh.command("motor status", timeout=2.0)
    assert r.lines[0] == "state    : running"
    assert len(r.lines) == 9
    assert con.sent == ["motor status", "fixture sync 1"]
    assert sh.command("motor status").latency_s >= 0


def test_parse_status():
    st = parse_status(STATUS.splitlines())
    assert st["state"] == "running"
    assert st["speed_rpm"] == pytest.approx(119.8)
    assert (st["i_ref"], st["i_hat"], st["i_bus"]) == pytest.approx((0.161, 0.159, 0.094))
    assert st["vm"] == pytest.approx(12.0) and st["duty"] == pytest.approx(0.587)
    assert st["faults"] == 0 and st["trips"] == 0 and st["ticks"] == 9300
    with pytest.raises(DutError):
        parse_status(["garbage"])


def test_parse_kv_line_and_capture():
    d = parse_kv_line("truth t=0.860000 i=0.15966 rpm=119.8317 itrip=0", "truth")
    assert d["t"] == pytest.approx(0.86) and d["rpm"] == pytest.approx(119.8317)
    with pytest.raises(DutError):
        parse_kv_line("params a=1", "truth")
    lines = ["cap_begin n=2 dec=1",
             "cap,100,3,0,0.0000,0.5000,0.0500,0.6000,0.000,10.000,12.000,0.000,0.5000",
             "cap,101,3,1,0.0000,1.9000,1.0000,0.6000,0.000,10.000,12.000,0.000,2.1000",
             "cap_end"]
    cap = parse_capture(lines)
    assert cap["tick"].tolist() == [100, 101]
    assert cap["faults"][1] == 1 and cap["i_true"][1] == pytest.approx(2.1)
    with pytest.raises(DutError):
        parse_capture(lines[:-1])


def test_dut_driver_on_fake_console():
    con = FakeConsole({"motor status": STATUS, "motor set speed 120.000": "ok",
                       "motor set speed 500.000": "refused: setpoint out of range",
                       "motor fault clear": "still active: 0x02 (STALL)",
                       "motor can": "rx ok 25, rejected 3, stale 0, refused 0; tx ok 237, err 0"})
    dut = MotorControllerDut(con)
    boot = dut.wait_boot(2.0)
    assert (boot.version, boot.board, boot.cal_state, boot.cal_vm) == \
        ("0.1.0", "native_sim/native", "ready", 12.0)
    assert dut.status()["mode"] == "speed"
    dut.set_speed(120)
    with pytest.raises(DutError, match="out of range"):
        dut.set_speed(500)
    assert dut.clear_faults() == 0x02
    assert dut.can_stats()["rx_rejected"] == 3


def test_fixture_commands_need_native_sim():
    dut = MotorControllerDut(FakeConsole({}), has_fixture=False)
    with pytest.raises(DutError):
        dut.truth()


def test_serial_transport_loopback():
    t = SerialTransport("loop://")
    try:
        start = t.position
        t.write(b"hello\n")
        assert t.wait_for(r"hello", start, 2.0)
    finally:
        t.close()


def test_wait_for_timeout():
    con = FakeConsole({})
    with pytest.raises(TimeoutError):
        con.wait_for("never", 0, 0.05)
    assert np.isfinite(con.position)
