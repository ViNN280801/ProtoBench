"""End-to-end two-process A41/UX10 test with real child GUIs on an isolated runtime dir."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

import pytest
from pytestqt.qtbot import QtBot

import protobench
from protobench import app as app_module
from protobench.application.protocol_editor import Draft
from protobench.infrastructure.profile_ini import parse_ini
from protobench.infrastructure.single_instance import endpoint_for

pytestmark = pytest.mark.qt


def _session_names(ini: Path) -> list[str] | None:
    if not ini.is_file():
        return None
    try:
        entries = parse_ini(ini.read_bytes()).entries
        raw = entries.get("session/names")
        if raw is None:
            return None
        loaded = json.loads(raw)
    except Exception:
        return None
    return loaded if isinstance(loaded, list) and all(isinstance(x, str) for x in loaded) else None


def _wait_until(condition: Callable[[], bool], timeout_s: float) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.05)
    return condition()


def _stop_child(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=3)
    except Exception:
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=10)
        except Exception:
            pass


@pytest.mark.slow
def test_two_real_processes_forward_open_session_and_check_start_isolated(
    qtbot: QtBot,
    tmp_path: Path,
    ui_ctx: object,
) -> None:
    from protobench.presentation.context import UiContext

    assert isinstance(ui_ctx, UiContext)
    worktree_src = Path(protobench.__file__).resolve().parents[1]
    assert worktree_src == Path(__file__).resolve().parents[2] / "src"

    rt_cm = tempfile.TemporaryDirectory(prefix="pb41rt-", dir="/tmp")
    rt_dir = Path(rt_cm.name)
    for sub in ("home", "xdg_cfg", "xdg_data", "xdg_cache"):
        (tmp_path / sub).mkdir(mode=0o700, exist_ok=True)
    env = dict(os.environ)
    env.update(
        {
            "TMPDIR": str(rt_dir),
            "HOME": str(tmp_path / "home"),
            "XDG_CONFIG_HOME": str(tmp_path / "xdg_cfg"),
            "XDG_DATA_HOME": str(tmp_path / "xdg_data"),
            "XDG_CACHE_HOME": str(tmp_path / "xdg_cache"),
            "QT_QPA_PLATFORM": "offscreen",
            "PYTHONPATH": str(worktree_src),
        }
    )
    ini = tmp_path / "shared.ini"
    euid = os.geteuid() if hasattr(os, "geteuid") else 0
    base_dir = rt_dir.resolve() / f"protobench-{euid}"
    ep = endpoint_for(ini, base_dir=base_dir)
    assert ep.path is not None and len(ep.name) < 108
    sock_path = ep.path
    sock_name = ep.name

    base_cmd = [sys.executable, "-m", "protobench", "--settings-file", str(ini)]
    p1 = subprocess.Popen(
        base_cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
    )
    children = [p1]
    try:
        assert _wait_until(
            lambda: (
                sock_path.exists()
                and p1.poll() is None
                and app_module.probe_local_server(sock_name, 100)
            ),
            25.0,
        ), f"first instance never started listening; poll={p1.poll()}"
        assert _session_names(ini) is None or isinstance(_session_names(ini), list)

        t0 = time.monotonic()
        second = subprocess.run(
            base_cmd, env=env, capture_output=True, text=True, timeout=20, check=False
        )
        second_elapsed = time.monotonic() - t0
        assert second.returncode == 0, second.stderr
        assert "Traceback" not in second.stderr
        assert second_elapsed < 8.0

        assert _wait_until(
            lambda: (names := _session_names(ini)) is not None and len(names) >= 2,
            10.0,
        ), f"session/names never grew to >=2: {_session_names(ini)}"
        names_after_second = _session_names(ini)
        assert names_after_second is not None
        assert p1.poll() is None

        # Positional protocol file is forwarded into a new session of the first instance.
        proto_file = tmp_path / "forwarded-proc.json"
        ui_ctx.protocol_files().save(
            Draft.new("Forwarded proc protocol", "0.1.0.0"), proto_file, None
        )
        third = subprocess.run(
            [*base_cmd, str(proto_file)],
            env=env,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        assert third.returncode == 0, third.stderr
        assert _wait_until(
            lambda: (
                (n := _session_names(ini)) is not None and len(n) >= len(names_after_second) + 1
            ),
            10.0,
        ), f"session/names after file forward: {_session_names(ini)}"
        assert p1.poll() is None

        # --check-start with the SAME settings file while the GUI is running stays separate.
        before_check = _session_names(ini)
        assert before_check is not None
        chk = subprocess.run(
            [sys.executable, "-m", "protobench", "--check-start", "--settings-file", str(ini)],
            env=env,
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
        assert chk.returncode == 0, chk.stderr
        assert "CHECK-START OK" in chk.stdout
        after_check = _session_names(ini)
        assert after_check is not None and len(after_check) == len(before_check)
        assert p1.poll() is None and sock_path.exists()
        assert app_module.probe_local_server(sock_name, 200) is True

        # Crash of first instance leaves a stale socket: a fresh launch recovers it,
        # becomes the server and serves a following second launch on the same profile.
        p1.kill()
        p1.wait(timeout=10)
        assert sock_path.exists()  # stale socket file left behind by SIGKILL

        p3 = subprocess.Popen(
            base_cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
        children.append(p3)
        assert _wait_until(
            lambda: (
                sock_path.exists()
                and p3.poll() is None
                and app_module.probe_local_server(sock_name, 100)
            ),
            25.0,
        ), "fresh instance did not recover stale socket"
        names_before_p3 = _session_names(ini)
        assert names_before_p3 is not None
        fourth = subprocess.run(
            base_cmd, env=env, capture_output=True, text=True, timeout=20, check=False
        )
        assert fourth.returncode == 0, fourth.stderr
        assert _wait_until(
            lambda: (n := _session_names(ini)) is not None and len(n) >= len(names_before_p3) + 1,
            10.0,
        )
    finally:
        for child in children:
            _stop_child(child)
        rt_cm.cleanup()
