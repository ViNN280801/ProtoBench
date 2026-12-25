"""Virtual-clock W28 R1 cleanup-after-cancel regressions without shortened timeouts."""

from __future__ import annotations

from typing import Any

import pytest

from protobench.application.programs import ProgramService
from protobench.domain.program.runner import RunOutcome, RunState, StopCommand

from integration.w28_fixtures import (
    PH_PROTOCOL_ID,
    PhotometerSim,
    TH_PROTOCOL_ID,
    ThermostatSim,
    VirtualRig,
    base_tree,
    load_experiment,
    photometer_protocol,
    thermostat_protocol,
)

pytestmark = pytest.mark.integration


def _role(
    rid: str, pid: str, timeout_ms: int, block_dl_ms: int, clean_to_ms: int
) -> dict[str, Any]:
    return {
        "id": rid,
        "protocol": {"id": pid},
        "response_timeout_ms": timeout_ms,
        "cleanup": {
            "stage": 1,
            "deadline_ms": block_dl_ms,
            "steps": [
                {
                    "id": f"co_{rid}",
                    "kind": "send",
                    "send": {
                        "role": rid,
                        "command": "lamp_off",
                        "timeout_ms": clean_to_ms,
                    },
                }
            ],
        },
    }


@pytest.mark.parametrize(
    "case",
    ("single_1500", "parallel_1500", "normal_monitor_800", "silent_read_2000"),
)
def test_w28_r1_virtual_cleanup_sends_lamp_off_with_long_inflight_timeouts(case: str) -> None:
    rig = VirtualRig()
    th_d, ph_d = ThermostatSim(), PhotometerSim()
    h_th = rig.add_handle("s_th", thermostat_protocol(), th_d)
    h_ph = rig.add_handle("s_ph", photometer_protocol(), ph_d)
    tree = base_tree(f"v_r1_{case}")
    if case == "parallel_1500":
        th_d.drop_cmd = "read_t"
        ph_d.drop_cmd = "measure"
        tree["roles"] = [
            _role("th", TH_PROTOCOL_ID, 1500, 1000, 300),
            _role("ph", PH_PROTOCOL_ID, 1500, 1000, 300),
        ]
        tree["program"] = [
            {
                "id": "par",
                "kind": "parallel",
                "join": "all",
                "timeout_ms": 3000,
                "branches": [
                    {
                        "id": "b_th",
                        "steps": [
                            {
                                "id": "s_th",
                                "kind": "send",
                                "send": {
                                    "role": "th",
                                    "command": "read_t",
                                    "timeout_ms": 1500,
                                },
                            }
                        ],
                    },
                    {
                        "id": "b_ph",
                        "steps": [
                            {
                                "id": "s_ph",
                                "kind": "send",
                                "send": {
                                    "role": "ph",
                                    "command": "measure",
                                    "timeout_ms": 1500,
                                },
                            }
                        ],
                    },
                ],
            }
        ]
    elif case == "normal_monitor_800":
        th_d.reply_delay_ns = 120 * 1_000_000
        tree["roles"] = [_role("th", TH_PROTOCOL_ID, 800, 500, 300)]
        tree["monitors"] = [
            {
                "id": "m_slow",
                "send": {"role": "th", "command": "read_t", "timeout_ms": 800},
                "period_ms": 15,
                "during_pause": True,
                "max_misses": 50,
            }
        ]
        tree["program"] = [
            {
                "id": "p",
                "kind": "send",
                "send": {
                    "role": "th",
                    "command": "set_t",
                    "params": {"target": 33},
                    "timeout_ms": 300,
                },
            }
        ]
    elif case == "silent_read_2000":
        th_d.drop_cmd = "read_t"
        tree["roles"] = [_role("th", TH_PROTOCOL_ID, 2000, 500, 300)]
        tree["program"] = [
            {
                "id": "s",
                "kind": "send",
                "send": {"role": "th", "command": "read_t", "timeout_ms": 2000},
            }
        ]
    else:
        th_d.drop_cmd = "read_t"
        tree["roles"] = [_role("th", TH_PROTOCOL_ID, 1500, 500, 300)]
        tree["program"] = [
            {
                "id": "s",
                "kind": "send",
                "send": {"role": "th", "command": "read_t", "timeout_ms": 1500},
            }
        ]
    doc = load_experiment(tree)
    svc = ProgramService(rig.clock, rig.timer)
    bindings = {"th": "s_th"}
    handles = {"s_th": h_th}
    if case == "parallel_1500":
        bindings["ph"] = "s_ph"
        handles["s_ph"] = h_ph
    svc.start(doc, bindings, handles)
    try:
        if case == "normal_monitor_800":
            ok_fin = rig.pump_until(lambda: svc.state is RunState.FINISHED, timeout_ms=3000)
            svc.pump()
        else:
            ok_sent = rig.pump_until(
                lambda: len(svc._active_txs) >= 1 and th_d.commands.count("read_t") >= 1,
                timeout_ms=2000,
            )
            assert ok_sent
            rig.advance_ms(10)
            assert svc.state is RunState.RUNNING and len(svc._active_txs) >= 1
            svc.on_event(StopCommand(rig.clock.monotonic_ns(), emergency=True))
            ok_fin = rig.pump_until(
                lambda: (
                    (svc.runner is not None and svc.runner.state is RunState.FINISHED)
                    or svc.state is RunState.FINISHED
                ),
                timeout_ms=3000,
            )
            svc.pump()
        rig.advance_ms(50)
        svc.pump()
        assert ok_fin and svc.done is not None
        assert all(v.value == "done" for v in svc.done.verdicts.values())
        assert th_d.lamp_on is False and "lamp_off" in th_d.commands
        if case == "parallel_1500":
            assert ph_d.lamp_on is False and "lamp_off" in ph_d.commands
            assert svc.done.outcome is RunOutcome.STOPPED
        elif case == "normal_monitor_800":
            assert svc.done.outcome is RunOutcome.COMPLETED
        else:
            assert svc.done.outcome is RunOutcome.STOPPED
            assert "lamp_off" in [e[1] for e in h_th.wire_events[-3:]]
    finally:
        svc.close()
        for _ in range(10):
            rig.advance_ms(50)
            svc.pump()
