# Vendored without changes from vehicle-state-estimation-sysid (vse/vehicle.py,
# commit 3dc4b8a), the dynamic-bicycle haul-truck model used as the plant of
# the J1939 HIL sequence. Keep in sync by copying, not by editing here.

"""Planar vehicle models of a haul-truck-like Ackermann vehicle (simulation only).

Dynamic bicycle model (CG reference, body-frame velocities vx, vy, yaw rate r)
with linear tires and a friction cap, a first-order steering actuator with
rate and angle limits, a first-order drive-force lag with transport delay,
and speed-dependent resistance (rolling + driveline + aerodynamic).

A kinematic bicycle model (rear-axle reference, no tire slip) is kept for
comparison and for low speeds, where the dynamic model is singular.

Truth state vector (VehicleState.as_array):
    X, Y, psi, vx, vy, r, delta, Fx
"""

from dataclasses import dataclass, field
import math

import numpy as np

G = 9.81


@dataclass
class VehicleParams:
    m: float = 60000.0          # kg, loaded mid-size haul truck
    Iz: float = 3.7e5           # kg m^2, yaw inertia
    lf: float = 2.2             # m, CG to front axle
    lr: float = 2.8             # m, CG to rear axle
    Cf: float = 1.8e6           # N/rad, front axle cornering stiffness
    Cr: float = 2.0e6           # N/rad, rear axle cornering stiffness
    mu: float = 0.6             # tire-road friction (gravel haul road)
    tau_steer: float = 0.25     # s, steering actuator time constant
    steer_rate_max: float = 0.35  # rad/s
    steer_max: float = 0.55     # rad
    F_max: float = 90000.0      # N, drive force at u = 1 (brake at u = -1)
    tau_drive: float = 0.6      # s, drive-force lag
    delay_drive: float = 0.25   # s, throttle transport delay
    c0: float = 0.02 * 60000.0 * G  # N, rolling resistance
    c1: float = 2500.0          # N/(m/s), driveline / viscous losses
    c2: float = 5.4             # N/(m/s)^2, aerodynamic drag
    width: float = 5.5          # m, for documentation of the lane margin

    @property
    def L(self):
        return self.lf + self.lr

    def resistance(self, v):
        """Speed-dependent resistance force (N), opposing forward motion."""
        v = max(v, 0.0)
        return (self.c0 * math.tanh(v / 0.2)) + self.c1 * v + self.c2 * v * v

    def understeer_gradient(self):
        """K_us in rad/(m/s^2)."""
        return self.m / self.L * (self.lr / self.Cf - self.lf / self.Cr)


@dataclass
class VehicleState:
    X: float = 0.0      # CG position, world frame (m)
    Y: float = 0.0
    psi: float = 0.0    # yaw (rad)
    vx: float = 0.0     # body longitudinal velocity (m/s)
    vy: float = 0.0     # body lateral velocity at CG (m/s)
    r: float = 0.0      # yaw rate (rad/s)
    delta: float = 0.0  # actual road-wheel steering angle (rad)
    Fx: float = 0.0     # actual drive force (N)

    def as_array(self):
        return np.array([self.X, self.Y, self.psi, self.vx, self.vy, self.r,
                         self.delta, self.Fx])

    @staticmethod
    def from_array(a):
        return VehicleState(*[float(v) for v in a])


def rear_axle(state: VehicleState, p: VehicleParams):
    """Rear-axle position (the estimator and controller reference point)."""
    return (state.X - p.lr * math.cos(state.psi), state.Y - p.lr * math.sin(state.psi))


def from_rear_axle(x_r, y_r, psi, v, p: VehicleParams):
    """Vehicle state with given rear-axle pose and speed, no lateral motion."""
    return VehicleState(X=x_r + p.lr * math.cos(psi), Y=y_r + p.lr * math.sin(psi),
                        psi=psi, vx=v)


def tire_forces(vx, vy, r, delta, p: VehicleParams):
    """Lateral axle forces (N) of the linear tire model with a friction cap."""
    vxs = max(vx, 0.5)
    alpha_f = delta - math.atan2(vy + p.lf * r, vxs)
    alpha_r = -math.atan2(vy - p.lr * r, vxs)
    fzf = p.m * G * p.lr / p.L
    fzr = p.m * G * p.lf / p.L
    Fyf = float(np.clip(p.Cf * alpha_f, -p.mu * fzf, p.mu * fzf))
    Fyr = float(np.clip(p.Cr * alpha_r, -p.mu * fzr, p.mu * fzr))
    return Fyf, Fyr


def dynamic_derivatives(s, p: VehicleParams):
    """Time derivatives of (X, Y, psi, vx, vy, r) for the dynamic bicycle model.

    delta and Fx are treated as inputs (held over the step).
    Returns (dX, dY, dpsi, dvx, dvy, dr).
    """
    X, Y, psi, vx, vy, r, delta, Fx = s
    Fyf, Fyr = tire_forces(vx, vy, r, delta, p)
    F_res = p.resistance(vx)
    dvx = (Fx - Fyf * math.sin(delta) - F_res) / p.m + vy * r
    dvy = (Fyf * math.cos(delta) + Fyr) / p.m - vx * r
    dr = (p.lf * Fyf * math.cos(delta) - p.lr * Fyr) / p.Iz
    c, sn = math.cos(psi), math.sin(psi)
    return np.array([vx * c - vy * sn, vx * sn + vy * c, r, dvx, dvy, dr])


def kinematic_derivatives(s, p: VehicleParams):
    """Kinematic bicycle about the rear axle, expressed for the CG state.

    No tire slip: the rear axle moves along the heading, yaw rate v tan(delta)/L.
    vy and r are set consistently (vy = lr * r).
    """
    X, Y, psi, vx, vy, r, delta, Fx = s
    r_k = vx * math.tan(delta) / p.L
    F_res = p.resistance(vx)
    dvx = (Fx - F_res) / p.m
    c, sn = math.cos(psi), math.sin(psi)
    vy_k = p.lr * r_k
    return np.array([vx * c - vy_k * sn, vx * sn + vy_k * c, r_k, dvx, 0.0, 0.0])


class Vehicle:
    """Truth vehicle with actuators. step() advances by dt with RK4."""

    V_KIN = 1.0  # m/s, below this the kinematic model is used

    def __init__(self, params: VehicleParams = None, state: VehicleState = None,
                 model: str = 'dynamic', dt: float = 0.01):
        self.p = params or VehicleParams()
        self.s = (state or VehicleState()).as_array()
        self.model = model
        self.dt = dt
        nd = int(round(self.p.delay_drive / dt))
        self._u_buf = [0.0] * max(nd, 0)
        self.accel_body = np.zeros(2)  # specific force at CG, body frame (ax, ay)

    @property
    def state(self):
        return VehicleState.from_array(self.s)

    def _deriv(self, s):
        if self.model == 'kinematic' or s[3] < self.V_KIN:
            d = kinematic_derivatives(s, self.p)
        else:
            d = dynamic_derivatives(s, self.p)
        return d

    def step(self, u_cmd: float, delta_cmd: float):
        """Advance one dt. u_cmd in [-1, 1] (drive/brake), delta_cmd in rad."""
        p, dt = self.p, self.dt
        # Throttle transport delay.
        u_cmd = float(np.clip(u_cmd, -1.0, 1.0))
        if self._u_buf:
            self._u_buf.append(u_cmd)
            u_eff = self._u_buf.pop(0)
        else:
            u_eff = u_cmd
        # Actuators (explicit, first-order with limits).
        delta_cmd = float(np.clip(delta_cmd, -p.steer_max, p.steer_max))
        ddelta = (delta_cmd - self.s[6]) / p.tau_steer
        ddelta = float(np.clip(ddelta, -p.steer_rate_max, p.steer_rate_max))
        self.s[6] = float(np.clip(self.s[6] + ddelta * dt, -p.steer_max, p.steer_max))
        F_target = u_eff * p.F_max
        self.s[7] += (F_target - self.s[7]) * (1.0 - math.exp(-dt / p.tau_drive))
        # Braking cannot push the vehicle backwards.
        # Chassis: RK4 on the first six states.
        s0 = self.s.copy()

        def f(x6):
            full = np.concatenate([x6, s0[6:]])
            return self._deriv(full)
        x = s0[:6]
        k1 = f(x)
        k2 = f(x + 0.5 * dt * k1)
        k3 = f(x + 0.5 * dt * k2)
        k4 = f(x + dt * k3)
        xn = x + dt / 6.0 * (k1 + 2 * k2 + 2 * k3 + k4)
        if xn[3] < 0.0:            # no reversing in this simulator
            xn[3] = 0.0
            xn[4] = 0.0
            xn[5] = 0.0
        if self.model == 'kinematic' or xn[3] < self.V_KIN:
            xn[5] = xn[3] * math.tan(self.s[6]) / p.L
            xn[4] = p.lr * xn[5]
        # Body-frame specific force at the CG (what an IMU at the CG measures).
        dvx = (xn[3] - x[3]) / dt
        dvy = (xn[4] - x[4]) / dt
        r_mid = 0.5 * (xn[5] + x[5])
        self.accel_body = np.array([dvx - 0.5 * (x[4] + xn[4]) * r_mid,
                                    dvy + 0.5 * (x[3] + xn[3]) * r_mid])
        self.s[:6] = xn
        return self.state


def linear_lateral_ss(p: VehicleParams, vx: float, include_actuator: bool = True):
    """Continuous linear lateral model at speed vx.

    States [vy, r] (+ delta if include_actuator), input delta (or delta_cmd).
    Returns (A, B).
    """
    a11 = -(p.Cf + p.Cr) / (p.m * vx)
    a12 = -(p.lf * p.Cf - p.lr * p.Cr) / (p.m * vx) - vx
    a21 = -(p.lf * p.Cf - p.lr * p.Cr) / (p.Iz * vx)
    a22 = -(p.lf ** 2 * p.Cf + p.lr ** 2 * p.Cr) / (p.Iz * vx)
    b1 = p.Cf / p.m
    b2 = p.lf * p.Cf / p.Iz
    if not include_actuator:
        return np.array([[a11, a12], [a21, a22]]), np.array([[b1], [b2]])
    A = np.array([[a11, a12, b1],
                  [a21, a22, b2],
                  [0.0, 0.0, -1.0 / p.tau_steer]])
    B = np.array([[0.0], [0.0], [1.0 / p.tau_steer]])
    return A, B
