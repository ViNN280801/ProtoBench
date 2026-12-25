"""Shared pure-Python simulator world physics (ES 11.1, AD A68, D10).

The world advances only through explicit ``at_ns``/``advance_to`` timestamps and a
seeded ``random.Random``. It never sleeps and never touches Qt, sockets or numpy.
"""

from __future__ import annotations

import math
import threading
from collections.abc import Mapping
from dataclasses import dataclass, replace
from random import Random

from typing import Protocol

from protobench.domain.expr import Value
from protobench.domain.simulator.world_protocol import model_absorbance


class WorldClockPort(Protocol):
    def monotonic_ns(self) -> int: ...


NS_PER_S = 1_000_000_000
NS_PER_MS = 1_000_000


@dataclass(frozen=True, slots=True)
class WorldConfig:
    """Thermostat and photometer physics parameters (times in seconds, temps in C)."""

    start_temp_c: float = 25.0
    tau_s: float = 2.5
    thermostat_noise_c: float = 0.004
    overshoot_c: float = 0.0
    overshoot_tau_s: float = 5.0
    photometer_noise: float = 0.001
    measurement_delay_ms: int = 20
    thermostat_reply_delay_ms: int = 2
    runaway_target_c: float = 96.0
    runaway_ramp_s: float = 2.0
    seed: int = 42

    def __post_init__(self) -> None:
        if self.tau_s <= 0 or self.overshoot_tau_s <= 0:
            raise ValueError("thermal time constants must be positive")
        if self.thermostat_noise_c < 0 or self.photometer_noise < 0:
            raise ValueError("noise amplitudes must be non-negative")
        if self.measurement_delay_ms < 0 or self.thermostat_reply_delay_ms < 0:
            raise ValueError("reply delays must be non-negative")
        if self.runaway_ramp_s <= 0:
            raise ValueError("runaway ramp duration must be positive")


class SimulatorWorld:
    """Coupled bath thermostat and photometer world with shared named variables."""

    def __init__(
        self,
        config: WorldConfig | None = None,
        *,
        seed: int | None = None,
        clock: WorldClockPort | None = None,
    ) -> None:
        base = config or WorldConfig()
        self.config = replace(base, seed=seed) if seed is not None else base
        self._rng = Random(self.config.seed)
        self._lock = threading.RLock()
        self._clock = clock
        start_ns = self._external_now() if self._clock is not None else 0
        self._now_ns = start_ns
        self._temp_c = float(self.config.start_temp_c)
        self.setpoint_c = float(self.config.start_temp_c)
        self.heater_on = True
        self.never_settle = False
        self.osc_amplitude_c = 0.3
        self.thermostat_muted = False
        self._overshoot_c = 0.0
        self._osc_seq = 0
        self._last_a = model_absorbance(self._temp_c)
        self._runaway_active = False
        self._runaway_target_c = float(self.config.runaway_target_c)
        self._runaway_start_ns = 0
        self._runaway_duration_ns = int(self.config.runaway_ramp_s * NS_PER_S)
        self._runaway_from_c = float(self.config.start_temp_c)
        self._runaway_reached_ns: int | None = None
        self._variables: dict[str, Value] = {}
        self._sync_variables_locked()

    def _external_now(self) -> int:
        assert self._clock is not None
        return self._clock.monotonic_ns()

    def _now(self) -> int:
        return self._external_now() if self._clock is not None else self._now_ns

    @property
    def now_ns(self) -> int:
        with self._lock:
            return max(self._now_ns, self._now())

    @property
    def temp_c(self) -> float:
        with self._lock:
            self._advance_locked(max(self._now_ns, self._now()))
            return self._temp_c

    @property
    def last_absorbance(self) -> float:
        return self._last_a

    @property
    def runaway_active(self) -> bool:
        return self._runaway_active

    @property
    def runaway_reached_ns(self) -> int | None:
        """Exact model timestamp when an active ramp first reaches its target."""
        return self._runaway_reached_ns

    @property
    def variables(self) -> Mapping[str, Value]:
        with self._lock:
            return dict(self._variables)

    def get_variable(self, name: str, default: Value | None = None) -> Value | None:
        with self._lock:
            return self._variables.get(name, default)

    def set_variable(self, name: str, value: Value) -> None:
        """Write a named variable; canonical world keys update physics state directly.

        Canonical keys ``bath_temp_c``, ``thermostat_setpoint_c`` and
        ``thermostat_heater_on`` are backed by the live world state so writes take
        effect immediately for temperature reads, relaxation and photometer ``A(T)``.
        """
        with self._lock:
            if name == "bath_temp_c":
                self._advance_locked(max(self._now_ns, self._now()))
                self._temp_c = float(value)
                self._variables[name] = self._temp_c
            elif name == "thermostat_setpoint_c":
                self.setpoint_c = float(value)
                self._variables[name] = self.setpoint_c
            elif name == "thermostat_heater_on":
                self.heater_on = bool(value)
                self._variables[name] = self.heater_on
            else:
                self._variables[name] = value

    def read_variable(self, name: str) -> Value | None:
        return self.get_variable(name)

    def write_variable(self, name: str, value: Value) -> None:
        self.set_variable(name, value)

    def advance_to(self, t_ns: int) -> float:
        with self._lock:
            self._advance_locked(t_ns)
            return self._temp_c

    def _advance_locked(self, t_ns: int) -> None:
        if t_ns < self._now_ns:
            raise ValueError("world clock cannot move backwards")
        dt_s = (t_ns - self._now_ns) / NS_PER_S
        if dt_s > 0:
            if self._runaway_active:
                total = max(1, self._runaway_duration_ns)
                elapsed = t_ns - self._runaway_start_ns
                progress = min(1.0, max(0.0, elapsed / total))
                self._temp_c = (
                    self._runaway_from_c
                    + (self._runaway_target_c - self._runaway_from_c) * progress
                )
                if progress >= 1.0 and self._runaway_reached_ns is None:
                    self._runaway_reached_ns = self._runaway_start_ns + total
                    self._temp_c = self._runaway_target_c
            else:
                self._temp_c = self._temperature_from(
                    self._temp_c, self.setpoint_c, self._overshoot_c, dt_s
                )
            self._overshoot_c *= math.exp(-dt_s / self.config.overshoot_tau_s)
            self._now_ns = t_ns
        self._sync_variables_locked()

    def _temperature_from(
        self, temp_c: float, setpoint_c: float, overshoot_drive: float, dt_s: float
    ) -> float:
        """Exact linear ODE solution over ``dt_s`` for first-order bath + decaying drive.

        ``dT/dt = (setpoint + B*exp(-t/tau_o) - T)/tau`` has closed-form solution
        ``T(t) = setpoint + (T0 - setpoint)*e1 + B*tau_o/(tau_o - tau)*(eo - e1)``
        with ``T(0) = T0`` (continuous at setpoint change, zero initial jump) and
        semi-group step invariance across arbitrary ``dt`` partitions. The returned
        temperature already contains the transient overshoot contribution once.
        """
        if dt_s <= 0:
            return temp_c
        tau = self.config.tau_s
        tau_o = self.config.overshoot_tau_s
        e1 = math.exp(-dt_s / tau)
        eo = math.exp(-dt_s / tau_o)
        if abs(tau_o - tau) <= 1e-12 * max(tau, tau_o):
            term = (dt_s / tau) * e1
        else:
            term = (tau_o / (tau_o - tau)) * (eo - e1)
        return setpoint_c + (temp_c - setpoint_c) * e1 + overshoot_drive * term

    def temperature_at(self, t_ns: int) -> float:
        """Pure noiseless preview at ``t_ns >= now`` without advancing or RNG draws.

        ``temperature_at``, ``temp_c`` and ``read_temperature`` share one canonical
        temperature state; noise is drawn only in ``read_temperature``.
        """
        with self._lock:
            if t_ns < self._now_ns:
                raise ValueError("preview time precedes world clock")
            dt_s = (t_ns - self._now_ns) / NS_PER_S
            if self._runaway_active:
                total = max(1, self._runaway_duration_ns)
                progress = min(1.0, max(0.0, (t_ns - self._runaway_start_ns) / total))
                return (
                    self._runaway_from_c
                    + (self._runaway_target_c - self._runaway_from_c) * progress
                )
            return self._temperature_from(self._temp_c, self.setpoint_c, self._overshoot_c, dt_s)

    def set_setpoint(self, target_c: float, at_ns: int | None = None) -> float:
        with self._lock:
            self._advance_locked(self._now() if at_ns is None else at_ns)
            self.setpoint_c = float(target_c)
            self.heater_on = True
            self._runaway_active = False
            self._runaway_reached_ns = None
            self._overshoot_c = float(self.config.overshoot_c)
            self._sync_variables_locked()
            return self._temp_c

    def safe_off(self, at_ns: int | None = None) -> float:
        with self._lock:
            self._advance_locked(self._now() if at_ns is None else at_ns)
            self.heater_on = False
            self._runaway_active = False
            self.setpoint_c = self._temp_c
            self._overshoot_c = 0.0
            self._sync_variables_locked()
            return self._temp_c

    def start_runaway(
        self,
        target_c: float | None = None,
        *,
        ramp_s: float | None = None,
        at_ns: int | None = None,
    ) -> None:
        duration_s = self.config.runaway_ramp_s if ramp_s is None else ramp_s
        if duration_s <= 0:
            raise ValueError("runaway ramp duration must be positive")
        with self._lock:
            self._advance_locked(self._now() if at_ns is None else at_ns)
            self._runaway_active = True
            self._runaway_target_c = (
                self.config.runaway_target_c if target_c is None else float(target_c)
            )
            self._runaway_start_ns = self._now_ns
            self._runaway_duration_ns = int(duration_s * NS_PER_S)
            self._runaway_from_c = self._temp_c
            self._runaway_reached_ns = None
            self._overshoot_c = 0.0

    def set_never_settle(self, enabled: bool = True, amplitude_c: float = 0.3) -> None:
        if amplitude_c < 0:
            raise ValueError("oscillation amplitude must be non-negative")
        with self._lock:
            self.never_settle = enabled
            self.osc_amplitude_c = amplitude_c

    def read_temperature(
        self,
        at_ns: int | None = None,
        *,
        osc_amplitude_c: float | None = None,
    ) -> float:
        with self._lock:
            self._advance_locked(self._now() if at_ns is None else at_ns)
            noise = (
                self._rng.uniform(-self.config.thermostat_noise_c, self.config.thermostat_noise_c)
                if self.config.thermostat_noise_c > 0
                else 0.0
            )
            amp = (
                self.osc_amplitude_c
                if (self.never_settle and osc_amplitude_c is None)
                else (osc_amplitude_c or 0.0)
            )
            if amp > 0 and not self._runaway_active:
                self._osc_seq += 1
                osc = amp if self._osc_seq % 2 == 1 else -amp
                return self.setpoint_c + osc + noise
            value = self._temp_c + noise
            if self._runaway_active:
                if self._temp_c >= self._runaway_target_c:
                    return max(self._runaway_target_c, value)
                return min(self._runaway_target_c, value)
            return value

    def read_absorbance(self, at_ns: int | None = None) -> float:
        with self._lock:
            self._advance_locked(self._now() if at_ns is None else at_ns)
            noise = (
                self._rng.uniform(-self.config.photometer_noise, self.config.photometer_noise)
                if self.config.photometer_noise > 0
                else 0.0
            )
            self._last_a = model_absorbance(self._temp_c) + noise
            self._variables["photometer_last_a"] = self._last_a
            return self._last_a

    def _sync_variables_locked(self) -> None:
        self._variables["bath_temp_c"] = self._temp_c
        self._variables["thermostat_setpoint_c"] = self.setpoint_c
        self._variables["thermostat_heater_on"] = self.heater_on
