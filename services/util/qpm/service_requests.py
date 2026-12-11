import json
import logging
import os
import threading
import time
from pathlib import Path

import util.qpm.util_qpm as uq

RUN_DIR_ENV = "QFW_QPM_RUN_DIR"
RELOAD_REQUEST_NAME = "reload-requested"
RELOAD_RESULT_NAME = "reload-result.json"
DRAIN_REQUEST_NAME = "drain-requested"
POLL_SECONDS = 1.0
DRAIN_REASON = "drain requested"


def _take_request(path):
	try:
		text = path.read_text(encoding="utf-8")
	except FileNotFoundError:
		return None
	path.unlink(missing_ok=True)
	return text.strip()


def _write_result(directory, result):
	staged = directory / f".{RELOAD_RESULT_NAME}.{os.getpid()}"
	staged.write_text(json.dumps(result, sort_keys=True) + "\n",
		encoding="utf-8")
	os.replace(staged, directory / RELOAD_RESULT_NAME)


def _reload(reload_device_entry):
	qpm = uq.running_qpm
	if qpm is not None:
		return qpm.reload_device_entry()
	if reload_device_entry is not None:
		return reload_device_entry()
	return uq.NO_DEVICE_ENTRY_RELOAD


def handle_reload_request(directory, reload_device_entry=None):
	request_id = _take_request(directory / RELOAD_REQUEST_NAME)
	if request_id is None:
		return False
	try:
		result = dict(_reload(reload_device_entry))
	except Exception as exc:
		logging.exception("device entry reload failed")
		result = {"applied": False, "error": str(exc)}
	result["request_id"] = request_id
	_write_result(directory, result)
	return True


def handle_drain_request(directory):
	timeout = _take_request(directory / DRAIN_REQUEST_NAME)
	if timeout is None:
		return False
	timeout_s = float(timeout) if timeout else None
	qpm = uq.running_qpm
	if qpm is None:
		uq.me.exit()
	else:
		qpm.shutdown(mode="graceful", timeout_s=timeout_s, reason=DRAIN_REASON)
	return True


def _watch(directory, reload_device_entry):
	while not uq.qpm_shutdown:
		try:
			handle_reload_request(directory, reload_device_entry)
			handle_drain_request(directory)
		except Exception:
			logging.exception("failed to handle a QPM service request")
		time.sleep(POLL_SECONDS)


def start_request_watcher(reload_device_entry=None):
	run_dir = os.environ.get(RUN_DIR_ENV)
	if not run_dir:
		return None
	thread = threading.Thread(
		target=_watch, args=(Path(run_dir), reload_device_entry),
		name="qfw-qpm-service-requests", daemon=True)
	thread.start()
	return thread
