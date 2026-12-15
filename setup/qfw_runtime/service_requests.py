import json
import time
import uuid
from pathlib import Path

RELOAD_REQUEST_NAME = "reload-requested"
RELOAD_RESULT_NAME = "reload-result.json"
DRAIN_REQUEST_NAME = "drain-requested"
POLL_SECONDS = 0.2
DEFAULT_RELOAD_TIMEOUT_SECONDS = 60
DEFAULT_DRAIN_TIMEOUT_SECONDS = 300
DRAIN_GRACE_SECONDS = 30


class ServiceRequestTimeout(RuntimeError):
    pass


def component_dir(component):
    return Path(component["pid_file"]).parent


def _read_result(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def request_reload(directory, timeout=DEFAULT_RELOAD_TIMEOUT_SECONDS):
    request_id = uuid.uuid4().hex
    request = directory / RELOAD_REQUEST_NAME
    request.write_text(request_id, encoding="utf-8")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        result = _read_result(directory / RELOAD_RESULT_NAME)
        if result and result.get("request_id") == request_id:
            return result
        time.sleep(POLL_SECONDS)
    request.unlink(missing_ok=True)
    raise ServiceRequestTimeout(
        f"the QPM in {directory} did not answer a reload within {timeout} s")


def request_drain(directory, timeout=DEFAULT_DRAIN_TIMEOUT_SECONDS):
    (directory / DRAIN_REQUEST_NAME).write_text(str(timeout), encoding="utf-8")


def wait_until(predicate, timeout):
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            return False
        time.sleep(POLL_SECONDS)
    return True
