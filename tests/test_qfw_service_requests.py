import argparse
import contextlib
import json
import threading
import time
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "setup"))

from qfw_runtime import process_state
from qfw_runtime import service_plane
from qfw_runtime import service_requests

SERVICE_ID = "qpm-iqm"
REQUEST_WAIT_SECONDS = 5


def _answer_reload(directory, result):
    request = directory / service_requests.RELOAD_REQUEST_NAME
    assert service_requests.wait_until(request.exists, REQUEST_WAIT_SECONDS)
    request_id = request.read_text()
    request.unlink()
    (directory / service_requests.RELOAD_RESULT_NAME).write_text(
        json.dumps(dict(result, request_id=request_id)))


def _qpm_state(tmp_path):
    component_dir = tmp_path / "services" / SERVICE_ID
    component_dir.mkdir(parents=True)
    component = {
        "role": "qpm",
        "service_id": SERVICE_ID,
        "state": "ready",
        "pid_file": str(component_dir / "pid"),
    }
    return {"components": {f"qpm:{SERVICE_ID}": component}}, component_dir


def test_a_reload_returns_the_qpms_answer(tmp_path):
    answer = threading.Thread(
        target=_answer_reload, args=(tmp_path, {"applied": True}))
    answer.start()

    result = service_requests.request_reload(tmp_path, REQUEST_WAIT_SECONDS)
    answer.join()

    assert result["applied"] is True


def test_an_unanswered_reload_times_out_and_withdraws_its_request(tmp_path):
    with pytest.raises(service_requests.ServiceRequestTimeout):
        service_requests.request_reload(tmp_path, timeout=0.3)

    assert not (tmp_path / service_requests.RELOAD_REQUEST_NAME).exists()


def test_a_graceful_stop_asks_each_qpm_to_drain_and_waits(
        tmp_path, monkeypatch):
    state, component_dir = _qpm_state(tmp_path)
    drain_request = component_dir / service_requests.DRAIN_REQUEST_NAME

    monkeypatch.setattr(
        service_plane, "_component_process_status",
        lambda component, state: (
            "gone" if drain_request.exists() else "alive"))
    requests = []
    monkeypatch.setattr(
        service_requests, "request_drain",
        lambda directory, timeout: (
            requests.append((directory, timeout)),
            drain_request.write_text(str(timeout))))

    started = time.monotonic()
    service_plane._drain_qpms(state, timeout=30)

    assert requests == [(component_dir, 30)]
    assert process_state.stop_request_path(
        state["components"][f"qpm:{SERVICE_ID}"]["pid_file"]).exists()
    assert time.monotonic() - started < REQUEST_WAIT_SECONDS


def test_stop_graceful_passes_the_drain_timeout(monkeypatch):
    stops = []
    monkeypatch.setattr(
        service_plane, "stop",
        lambda run_dir, drain_timeout=None: stops.append(drain_timeout) or {})
    monkeypatch.setattr(service_plane, "_print_state", lambda state: None)

    service_plane.qpm_service_main(
        ["stop", "--run-dir", "/run/qfw", "--graceful", "--drain-timeout", "45"])
    service_plane.qpm_service_main(["stop", "--run-dir", "/run/qfw"])

    assert stops == [45.0, None]


def test_reload_fails_when_a_qpm_needs_a_restart(monkeypatch, capsys):
    monkeypatch.setattr(
        service_plane, "reload", lambda run_dir, timeout: {
            SERVICE_ID: {"applied": False, "restart_required": ["provider"]}})

    assert service_plane.qpm_service_main(["reload", "--run-dir", "/run/qfw"]) == 1
    assert json.loads(capsys.readouterr().out)[SERVICE_ID][
        "restart_required"] == ["provider"]


def test_a_manager_whose_plane_was_stopped_elsewhere_exits_cleanly(
        monkeypatch):
    written = []
    monkeypatch.setattr(service_plane, "start", lambda args: {})
    monkeypatch.setattr(
        service_plane, "_state_lock", lambda run_dir: contextlib.nullcontext())
    monkeypatch.setattr(service_plane, "_read_state", lambda run_dir: {})
    monkeypatch.setattr(
        service_plane, "_write_state", lambda state: written.append(dict(state)))
    monkeypatch.setattr(service_plane, "_print_state", lambda state: None)
    monkeypatch.setattr(
        service_plane, "status", lambda run_dir: {"state": "stopped"})

    returncode = service_plane.run(
        argparse.Namespace(run_dir="/run/qfw", poll_interval=0.1))

    assert returncode == 0
    assert all(state.get("state") != "error" for state in written)
