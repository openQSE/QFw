import os
import threading

from util.device_access import validate_credential_configuration
from . import device_entry
from .svc_qpm import device_limits

CREDENTIAL_MODE_ENV = "QFW_QPM_CREDENTIAL_MODE"
RESTART_KEYS = frozenset({
	"id", "provider", "libraries", "preference", "execution_owner", "caps",
	"resource_type",
})

_reload_lock = threading.Lock()


def changed_keys(previous, current):
	return sorted(
		key for key in previous.keys() | current.keys()
		if previous.get(key) != current.get(key))


def _validate(entry):
	if os.environ.get(CREDENTIAL_MODE_ENV, "").strip().lower() == "required":
		validate_credential_configuration(entry.path, entry.descriptor["id"])
	device_limits(entry.descriptor)


def reload_device_entry(qpm=None, refresh_registration=None):
	with _reload_lock:
		previous = device_entry.process_device_entry()
		current = device_entry.read_device_entry()
		changed = changed_keys(previous.descriptor, current.descriptor)
		restart_required = sorted(RESTART_KEYS.intersection(changed))
		applied = not restart_required
		if applied:
			_validate(current)
			if qpm is not None:
				qpm.configure_device_limits(current.descriptor)
			device_entry.replace_process_device_entry(current)
			if qpm is not None:
				qpm.qrc.update_descriptor(current.descriptor)
			if changed and refresh_registration is not None:
				refresh_registration()
		return {
			"applied": applied,
			"changed": changed,
			"restart_required": restart_required,
			"device_entry": (
				qpm.device_entry_report() if qpm is not None
				else device_entry.process_device_entry().report()),
		}
