"""End-to-end two-process test with real child GUIs on an isolated runtime dir."""

from __future__ import annotations

import importlib
import json
import os
import subprocess
import sys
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


def _stop_child(proc: subprocess.Popen[str], *, crash: bool = False) -> None:
    if proc.poll() is not None:
        return
    # The Windows venv launcher can exit before the interpreter releases the profile.
    if sys.platform == "win32":
        psutil = importlib.import_module("psutil")
        try:
            children = psutil.Process(proc.pid).children()
        except psutil.NoSuchProcess:
            children = []
        for child in children:
            try:
                child.kill()
                child.wait(timeout=10)
            except psutil.NoSuchProcess:
                pass
    if crash:
        proc.kill()
        proc.wait(timeout=10)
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


def _child_env(tmp_path: Path) -> dict[str, str]:
    for sub in ("home", "xdg_cfg", "xdg_data", "xdg_cache", "tmp"):
        (tmp_path / sub).mkdir(mode=0o700, exist_ok=True)
    return {
        **os.environ,
        "TMPDIR": str(tmp_path / "tmp"),
        "HOME": str(tmp_path / "home"),
        "APPDATA": str(tmp_path / "xdg_cfg"),
        "XDG_CONFIG_HOME": str(tmp_path / "xdg_cfg"),
        "XDG_DATA_HOME": str(tmp_path / "xdg_data"),
        "XDG_CACHE_HOME": str(tmp_path / "xdg_cache"),
        "QT_QPA_PLATFORM": "offscreen",
        "PYTHONPATH": str(Path(protobench.__file__).resolve().parents[1]),
    }


def _recover_after_child_exit(ini: Path) -> None:
    server = app_module.SingleInstanceServer(endpoint_for(ini))
    try:
        assert server.start()
    finally:
        server.close()


@pytest.mark.slow
def test_two_real_processes_forward_open_session_and_check_start_isolated(
    qtbot: QtBot,
    tmp_path: Path,
    ui_ctx: object,
) -> None:
    from protobench.presentation.context import UiContext

    assert isinstance(ui_ctx, UiContext)
    env = _child_env(tmp_path)
    ini = tmp_path / "shared.ini"
    ep = endpoint_for(ini)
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
                (sock_path is None or sock_path.exists())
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
        assert second_elapsed < 5.0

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
        before_bytes = ini.read_bytes()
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
        assert ini.read_bytes() == before_bytes
        after_check = _session_names(ini)
        assert after_check is not None and len(after_check) == len(before_check)
        assert p1.poll() is None and (sock_path is None or sock_path.exists())
        assert app_module.probe_local_server(sock_name, 200) is True

        # Crash of first instance leaves a stale socket: a fresh launch recovers it,
        # becomes the server and serves a following second launch on the same profile.
        _stop_child(p1, crash=True)
        assert sock_path is None or sock_path.exists()

        p3 = subprocess.Popen(
            base_cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )
        children.append(p3)
        assert _wait_until(
            lambda: (
                (sock_path is None or sock_path.exists())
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
        _recover_after_child_exit(ini)


_COLD_START = """
import os
from pathlib import Path
import sys
import time
from protobench import app

folder = Path(sys.argv[1])
build = app.build
def record_build(*args, **kwargs):
    (folder / f'{os.getpid()}.owner').touch()
    return build(*args, **kwargs)

app.build = record_build
(folder / f'{os.getpid()}.ready').touch()
deadline = time.monotonic() + 15
while not (folder / 'start').exists():
    if time.monotonic() > deadline:
        sys.exit(5)
    time.sleep(0.01)

sys.exit(app.main(["--settings-file", str(folder / "cold.ini")]))
"""


@pytest.mark.slow
def test_simultaneous_cold_starts_build_only_one_window(qtbot: QtBot, tmp_path: Path) -> None:
    ini = tmp_path / "cold.ini"
    children: list[subprocess.Popen[str]] = []
    env = _child_env(tmp_path)
    try:
        for index in range(2):
            private_tmp = tmp_path / f"tmp-{index}"
            private_tmp.mkdir()
            children.append(
                subprocess.Popen(
                    [sys.executable, "-c", _COLD_START, str(tmp_path)],
                    env={**env, "TMPDIR": str(private_tmp)},
                    text=True,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                )
            )
        assert _wait_until(lambda: len(list(tmp_path.glob("*.ready"))) == 2, 15.0)
        (tmp_path / "start").touch()
        assert _wait_until(lambda: any(p.poll() is not None for p in children), 5.0)
        finished = [p for p in children if p.poll() is not None]
        assert len(finished) == 1
        assert finished[0].returncode == 0, finished[0].communicate(timeout=2)[1]
        assert _wait_until(lambda: len(_session_names(ini) or []) == 2, 3.0)
        assert len(list(tmp_path.glob("*.owner"))) == 1
        assert sum(p.poll() is None for p in children) == 1
    finally:
        for child in children:
            _stop_child(child)
        _recover_after_child_exit(ini)
