import hashlib
import threading
import time
from dataclasses import dataclass

from defw_exception import DEFwExecutionError
from util.device_access import device_access_config_path
from . import descriptor as descriptors

READ_ATTEMPTS = 3


def file_sha256(path):
	try:
		with open(path, "rb") as stream:
			return hashlib.sha256(stream.read()).hexdigest()
	except FileNotFoundError:
		return None


@dataclass(frozen=True)
class DeviceEntry:
	descriptor: dict
	path: str
	sha256: str
	read_at_ns: int

	def report(self):
		return {
			"device_id": self.descriptor.get("id"),
			"path": self.path,
			"sha256": self.sha256,
			"read_at_ns": self.read_at_ns,
			"file_changed": file_sha256(self.path) != self.sha256,
		}


def read_device_entry():
	path = device_access_config_path()
	for _ in range(READ_ATTEMPTS):
		before = file_sha256(path)
		descriptor = descriptors.resolve_descriptor()
		if file_sha256(path) == before:
			return DeviceEntry(descriptor, path, before, time.time_ns())
	raise DEFwExecutionError(
		f"QFw device access config {path} changed on each of "
		f"{READ_ATTEMPTS} reads")


_process_entry = None
_process_entry_lock = threading.Lock()


def process_device_entry():
	global _process_entry
	with _process_entry_lock:
		if _process_entry is None:
			_process_entry = read_device_entry()
		return _process_entry


def forget_process_device_entry():
	global _process_entry
	with _process_entry_lock:
		_process_entry = None


def replace_process_device_entry(entry):
	global _process_entry
	with _process_entry_lock:
		_process_entry = entry
