import hashlib

import pytest

from svc_lib_qpm import descriptor as descriptors
from svc_lib_qpm import device_entry
from svc_lib_qpm.svc_qpm import QPM

DEVICE_ID = "ornl-iqm-20q"


def _device_access(num_qubits, max_shots):
	return (
		"qpus:\n"
		f"  {DEVICE_ID}:\n"
		"    provider: iqm\n"
		"    provider-device-id: default\n"
		"    url: https://qpu.example/\n"
		"    credential-db: /nonexistent/qpu-users.json\n"
		f"    num-qubits: {num_qubits}\n"
		f"    max-shots: {max_shots}\n")


@pytest.fixture
def device_access_file(tmp_path, monkeypatch):
	path = tmp_path / "device-access.yaml"
	path.write_text(_device_access(num_qubits=20, max_shots=1000))
	monkeypatch.setenv("QFW_DEVICE_ACCESS_CFG", str(path))
	monkeypatch.setenv("QFW_QPU_DEVICE_ID", DEVICE_ID)
	return path


class _Controller:
	def get_service_summary(self, **_):
		return {"state": "IDLE"}


def _shim_qpm():
	qpm = QPM.__new__(QPM)
	qpm.controller_telemetry = lambda: {}
	qpm.controller = _Controller()
	qpm.qrc = None
	return qpm


def _sha256(path):
	return hashlib.sha256(path.read_bytes()).hexdigest()


def test_the_summary_names_the_file_and_contents_the_qpm_read(
		device_access_file):
	entry = device_entry.process_device_entry()

	report = _shim_qpm().get_service_summary()["device_entry"]

	assert report == {
		"device_id": DEVICE_ID,
		"path": str(device_access_file),
		"sha256": _sha256(device_access_file),
		"read_at_ns": entry.read_at_ns,
		"file_changed": False,
	}


def test_the_summary_shows_a_file_edited_after_the_read(device_access_file):
	device_entry.process_device_entry()
	device_access_file.write_text(_device_access(num_qubits=54, max_shots=1000))

	assert _shim_qpm().get_service_summary()["device_entry"]["file_changed"]


def test_registration_advertises_the_entry_the_running_qpm_read(
		device_access_file):
	qpm = _shim_qpm()
	assert qpm.query()["properties"]["num_qubits"] == 20
	device_access_file.write_text(_device_access(num_qubits=54, max_shots=50))

	assert qpm.query()["properties"]["num_qubits"] == 20
	assert qpm._max_shots() == 1000


def test_an_entry_edited_during_the_read_is_read_again(
		device_access_file, monkeypatch):
	resolve = descriptors.resolve_descriptor
	edits = [_device_access(num_qubits=54, max_shots=1000)]

	def resolve_then_edit():
		resolved = resolve()
		if edits:
			device_access_file.write_text(edits.pop())
		return resolved
	monkeypatch.setattr(descriptors, "resolve_descriptor", resolve_then_edit)

	entry = device_entry.read_device_entry()

	assert entry.descriptor["num_qubits"] == 54
	assert entry.sha256 == _sha256(device_access_file)
