"""The haul-truck model as a J1939 network: simulated engine (SA 0x00) and
brake (SA 0x0B) controllers publishing the vehicle state on a vcan bus.

The plant is the dynamic-bicycle model of vehicle-state-estimation-sysid
(``haul_truck.py``, 60 t, vendored). It runs in its own process in real
time with a 10 ms step; a scripted driver (speed PI + a lane change)
drives a 60 s cycle: standstill, acceleration to 8 m/s, a lane change,
braking to a stop.

Published messages (rates are this simulation's configuration):

======  =====  ======  ====================================================
PGN     SA     period  parameters
======  =====  ======  ====================================================
EEC1    0x00   20 ms   SPN 190 engine speed, 513 actual torque, 512 demand
CCVS1   0x00   100 ms  SPN 84 wheel-based speed, 597 brake switch, 70 park brake
EBC1    0x0B   100 ms  SPN 521 brake pedal position
VDC2    0x0B   10 ms   SPN 1807 steering wheel angle, 1808 yaw rate,
                       1809 lateral / 1810 longitudinal acceleration
DM1     both   1 s     active DTCs (and on change)
======  =====  ======  ====================================================

Drivetrain and steering values that the model does not have are derived
with stated assumptions: tyre radius 1.3 m, six gear ratios times a final
drive, idle 700 rpm, steering ratio 20. Only the brake controller has a
diagnostic: a yaw-rate plausibility check (yaw rate vs lateral
acceleration / speed above 2 m/s, 0.04 rad/s for 0.5 s) that sets
SPN 1808 FMI 2 (data erratic) with the amber lamp and sends the yaw rate
as "error" while active. ``inject("yaw_rate_offset", 0.08)`` adds a bias
to the simulated yaw-rate sensor.

Every message sent is logged with its host send time and the physical
values encoded, so the tester can compare what it decodes with the truth.
"""

from __future__ import annotations

import math
import multiprocessing as mp
import time
import traceback

from hilstation.j1939.dm import Dtc, Lamps, encode_dm
from hilstation.j1939.ids import PGN_DM1, PGN_SOFT
from hilstation.j1939.params import CCVS1, EBC1, EEC1, VDC2

SA_ENGINE = 0x00
SA_BRAKES = 0x0B
DT = 0.01
CYCLE_S = 60.0
TYRE_R = 1.3
GEARS = (3.5, 2.4, 1.7, 1.25, 1.0, 0.8)
FINAL_DRIVE = 10.0
IDLE_RPM = 700.0
STEER_RATIO = 20.0
YAW_TOL = 0.04
YAW_PERSIST_S = 0.5
YAW_HEAL_S = 1.0
SPN_YAW_RATE = 1808


def speed_ref(t: float) -> float:
    c = t % CYCLE_S
    if c < 3.0:
        return 0.0
    if c < 45.0:
        return min(8.0, 0.5 * (c - 3.0))
    return max(0.0, 8.0 - 1.0 * (c - 45.0))


def steer_ref(t: float) -> float:
    c = t % CYCLE_S
    if 28.0 <= c < 36.0:
        return 0.08 * math.sin(2 * math.pi * (c - 28.0) / 8.0)
    return 0.0


class _Driver:
    def __init__(self, params):
        self.p = params
        self.i = 0.0

    def __call__(self, t: float, v: float) -> float:
        vr = speed_ref(t)
        if vr == 0.0 and v < 0.3:
            self.i = 0.0
            return -0.3  # hold the truck with the service brake
        e = vr - v
        self.i = min(max(self.i + 0.05 * e * DT, -0.3), 0.3)
        ff = self.p.resistance(max(v, 0.0)) / self.p.F_max
        return min(max(ff + 0.5 * e + self.i, -1.0), 1.0)


class _Drivetrain:
    def __init__(self):
        self.gear = 0

    def engine_rpm(self, v: float) -> float:
        wheel_rpm = max(v, 0.0) / TYRE_R * 60.0 / (2 * math.pi)
        rpm = wheel_rpm * GEARS[self.gear] * FINAL_DRIVE
        if rpm > 1800.0 and self.gear < len(GEARS) - 1:
            self.gear += 1
        elif rpm < 1000.0 and self.gear > 0:
            self.gear -= 1
        rpm = wheel_rpm * GEARS[self.gear] * FINAL_DRIVE
        return max(rpm, IDLE_RPM)


class _YawMonitor:
    """Brake controller's yaw-rate plausibility check -> one DTC."""

    def __init__(self):
        self.active = False
        self.oc = 0
        self.bad_since = None
        self.good_since = None

    def update(self, t, r_meas, ay, vx) -> bool:
        """Returns True if the active state changed."""
        if vx < 2.0:
            self.bad_since = None
            return False
        bad = abs(r_meas - ay / vx) > YAW_TOL
        if bad:
            self.good_since = None
            self.bad_since = t if self.bad_since is None else self.bad_since
            if not self.active and t - self.bad_since >= YAW_PERSIST_S:
                self.active = True
                self.oc = min(self.oc + 1, 126)
                return True
        else:
            self.bad_since = None
            self.good_since = t if self.good_since is None else self.good_since
            if self.active and t - self.good_since >= YAW_HEAL_S:
                self.active = False
                return True
        return False

    def dm1(self) -> bytes:
        if self.active:
            return encode_dm(Lamps(amber=1), [Dtc(SPN_YAW_RATE, 2, self.oc)])
        return encode_dm(Lamps())


def _child(channel: str, conn, speedup: float) -> None:
    from hilstation.j1939.node import J1939Node
    from hilstation.plant.haul_truck import Vehicle, VehicleParams

    engine = J1939Node(channel, SA_ENGINE)
    brakes = J1939Node(channel, SA_BRAKES)
    engine.responders[PGN_SOFT] = lambda req: b"\x01haul-truck-sim engine model 1.0*"
    p = VehicleParams()
    veh = Vehicle(p, dt=DT)
    drv = _Driver(p)
    dtn = _Drivetrain()
    mon = _YawMonitor()
    faults = {}
    truth = []
    events = []
    t_sim = 0.0
    k = 0
    next_dm1 = 0.0
    t0 = time.monotonic()
    late_max = 0.0

    def send(node, pdef, values, sa):
        data = pdef.encode(values)
        t_send = time.monotonic()
        node.send(pdef.pgn, data, priority=pdef.priority)
        truth.append((t_send, pdef.pgn, sa, values))

    conn.send(("ready", time.monotonic()))
    try:
        while True:
            while conn.poll():
                cmd = conn.recv()
                op = cmd[0]
                if op == "stop":
                    conn.send(("stopped", {"late_max_s": late_max, "steps": k,
                                           "tx_errors": engine.tx_errors + brakes.tx_errors}))
                    return
                if op == "inject":
                    faults[cmd[1]] = cmd[2]
                    events.append((time.monotonic(), "inject", cmd[1], cmd[2]))
                    conn.send(("ok", time.monotonic()))
                elif op == "clear":
                    faults.pop(cmd[1], None)
                    events.append((time.monotonic(), "clear", cmd[1], None))
                    conn.send(("ok", time.monotonic()))
                elif op == "state":
                    s = veh.state
                    conn.send(("state", {"t": t_sim, "vx": s.vx, "r": s.r, "delta": s.delta,
                                         "gear": dtn.gear + 1, "yaw_dtc": mon.active,
                                         "tx_errors": engine.tx_errors + brakes.tx_errors}))
                elif op == "truth":
                    since = cmd[1]
                    conn.send(("truth", [x for x in truth if x[0] >= since]))
                elif op == "messages":
                    conn.send(("messages", [(m.pgn, m.sa, m.mode, len(m.data), m.data,
                                             m.t_start, m.t_end) for m in engine.messages]))
                elif op == "engine_rx_drop":
                    seqs = set(cmd[1])
                    dropped = []

                    def drop(cid, data, seqs=seqs, dropped=dropped):
                        if (cid >> 16) & 0xFF == 0xEB and data[0] in seqs and data[0] not in dropped:
                            dropped.append(data[0])
                            return True
                        return False
                    engine.rx_drop = drop if seqs else None
                    conn.send(("ok", time.monotonic()))
                elif op == "engine_frames":  # (kernel rx time, id, data) from one source
                    since, sa = cmd[1], cmd[2]
                    conn.send(("frames", [(f.t, f.can_id, f.data) for f in list(engine.frames)
                                          if f.t >= since and f.can_id & 0xFF == sa]))
                elif op == "engine_events":
                    conn.send(("events", [(e.t, e.kind, e.peer, e.pgn, e.detail)
                                          for e in engine.tp.events]))
            # ---- one plant step
            s = veh.s
            u = drv(t_sim, s[3])
            veh.step(u, steer_ref(t_sim))
            t_sim += DT
            k += 1
            st = veh.state
            ax, ay = float(veh.accel_body[0]), float(veh.accel_body[1])
            r_meas = st.r + faults.get("yaw_rate_offset", 0.0)
            if mon.update(t_sim, r_meas, ay, st.vx):
                brakes.send(PGN_DM1, mon.dm1())
                truth.append((time.monotonic(), PGN_DM1, SA_BRAKES, {"yaw_dtc": mon.active}))
            # ---- messages due in this step (period in steps of 10 ms)
            send(brakes, VDC2, {
                "steering_wheel_angle": st.delta * STEER_RATIO,
                "yaw_rate": "error" if mon.active else r_meas,
                "lateral_acceleration": ay,
                "longitudinal_acceleration": ax}, SA_BRAKES)
            if k % 2 == 0:
                send(engine, EEC1, {
                    "engine_torque_mode": 0,
                    "drivers_demand_torque": max(u, 0.0) * 100.0,
                    "actual_engine_torque": max(st.Fx, 0.0) / p.F_max * 100.0,
                    "engine_speed": dtn.engine_rpm(st.vx),
                    "controlling_device_sa": SA_ENGINE}, SA_ENGINE)
            if k % 10 == 0:
                send(engine, CCVS1, {
                    "parking_brake_switch": 1 if (t_sim % CYCLE_S) < 2.0 else 0,
                    "wheel_based_vehicle_speed": st.vx * 3.6,
                    "brake_switch": 1 if u < 0 else 0}, SA_ENGINE)
                send(brakes, EBC1, {"brake_pedal_position": max(-u, 0.0) * 100.0}, SA_BRAKES)
            if t_sim >= next_dm1:
                next_dm1 += 1.0
                engine.send(PGN_DM1, encode_dm(Lamps()))
                brakes.send(PGN_DM1, mon.dm1())
            # ---- real time
            target = t0 + k * DT / speedup
            now = time.monotonic()
            if target > now:
                time.sleep(target - now)
            else:
                late_max = max(late_max, now - target)
    except Exception:  # pragma: no cover - reported to the parent
        conn.send(("error", traceback.format_exc()))
    finally:
        engine.close()
        brakes.close()


class TruckSim:
    """Parent-side handle of the truck process."""

    def __init__(self, channel: str, speedup: float = 1.0) -> None:
        ctx = mp.get_context("spawn")
        self._conn, child = ctx.Pipe()
        self.proc = ctx.Process(target=_child, args=(channel, child, speedup),
                                name="truck-sim", daemon=True)
        self.proc.start()
        tag, self.t_start = self._recv(20.0)
        if tag != "ready":
            raise RuntimeError(f"truck simulation did not start: {tag}")
        self.stats: dict = {}

    def _recv(self, timeout: float = 5.0):
        if not self._conn.poll(timeout):
            raise TimeoutError("truck simulation did not answer")
        msg = self._conn.recv()
        if msg[0] == "error":
            raise RuntimeError("truck simulation failed:\n" + msg[1])
        return msg

    def _call(self, *cmd, timeout: float = 5.0):
        self._conn.send(cmd)
        return self._recv(timeout)[1]

    def inject(self, fault: str, value: float) -> float:
        """Returns the host time the fault was applied."""
        return self._call("inject", fault, value)

    def clear(self, fault: str) -> float:
        return self._call("clear", fault)

    def state(self) -> dict:
        return self._call("state")

    def truth(self, since: float = 0.0) -> list:
        return self._call("truth", since, timeout=30.0)

    def engine_messages(self) -> list:
        return self._call("messages")

    def engine_events(self) -> list:
        return self._call("engine_events")

    def engine_frames(self, since: float, sa: int) -> list:
        """Frames from source ``sa`` received by the engine node (kernel timestamps)."""
        return self._call("engine_frames", since, sa)

    def engine_rx_drop(self, seqs) -> None:
        self._call("engine_rx_drop", list(seqs))

    def wait_until(self, pred, timeout: float, poll: float = 0.1) -> dict:
        end = time.monotonic() + timeout
        while True:
            st = self.state()
            if pred(st):
                return st
            if time.monotonic() > end:
                raise TimeoutError(f"truck state condition not reached: {st}")
            time.sleep(poll)

    def stop(self) -> None:
        if self.proc.is_alive():
            try:
                self.stats = self._call("stop")
            except Exception:
                pass
            self.proc.join(timeout=5.0)
            if self.proc.is_alive():
                self.proc.terminate()
                self.proc.join(timeout=2.0)
