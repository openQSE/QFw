import hashlib
import importlib.util
import json
import pathlib

import pytest

import util.qpm.util_circuit as util_circuit
import util.qpm.util_qpm as util_qpm
from defw_exception import DEFwExecutionError
from svc_lib_qpm import descriptor as descriptors
from svc_lib_qpm import device_entry, reload as device_reload
from svc_lib_qpm.svc_qpm import QPM
from tests.mock.fakes import FakeAdmissionContext, FakeSchedulerContext
from util.qpm import service_requests
from util.qpm.controller import _clear_target_controllers_for_tests

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
SERVICE_PLANE_REQUESTS = REPO_ROOT / "setup" / "qfw_runtime" / "service_requests.py"
DEVICE_ID = "ornl-iqm-20q"
FIRST_URL = "https://qpu.example/"
SECOND_URL = "https://qpu-2.example/"
CID = "cid-1"


def _device_access(num_qubits=20, max_shots=1000, url=FIRST_URL,
		   provider="iqm", max_concurrent_jobs=2):
	return (
		"qpus:\n"
		f"  {DEVICE_ID}:\n"
		f"    provider: {provider}\n"
		"    provider-device-id: default\n"
		f"    url: {url}\n"
		"    credential-db: /nonexistent/qpu-users.json\n"
		"    libraries: qrmi\n"
		f"    num-qubits: {num_qubits}\n"
		f"    max-shots: {max_shots}\n"
		f"    max-concurrent-jobs: {max_concurrent_jobs}\n")


@pytest.fixture
def device_access_file(tmp_path, monkeypatch):
	path = tmp_path / "device-access.yaml"
	path.write_text(_device_access())
	monkeypatch.setenv("QFW_DEVICE_ACCESS_CFG", str(path))
	monkeypatch.setenv("QFW_QPU_DEVICE_ID", DEVICE_ID)
	return path


@pytest.fixture
def shim_qpm(device_access_file, monkeypatch):
	_clear_target_controllers_for_tests()
	monkeypatch.setenv("QFW_QPM_ASSIGNED_HOSTS", "h1")
	monkeypatch.setattr(util_qpm, "qpm_initialized", True)
	monkeypatch.setattr(util_qpm, "qpm_directory_registered", True)
	monkeypatch.setattr(
		util_circuit, "MAX_QUBITS_PP", util_circuit.MAX_QUBITS_PP)
	yield QPM(
		start=False, admission_context_factory=FakeAdmissionContext,
		scheduler_context_factory=FakeSchedulerContext)
	_clear_target_controllers_for_tests()


def _sha256(path):
	return hashlib.sha256(path.read_bytes()).hexdigest()


def _driver(qpm):
	(driver,) = qpm.qrc._drivers
	return driver


def _reload(qpm, refreshes=None):
	refreshes = [] if refreshes is None else refreshes
	return device_reload.reload_device_entry(
		qpm, refresh_registration=lambda: refreshes.append(True))


def test_status_reports_the_device_entry(shim_qpm, device_access_file):
	entry = device_entry.process_device_entry()

	report = shim_qpm.get_service_summary()["device_entry"]

	assert report == {
		"device_id": DEVICE_ID,
		"path": str(device_access_file),
		"sha256": _sha256(device_access_file),
		"read_at_ns": entry.read_at_ns,
		"file_changed": False,
		"device_profile_version": report["device_profile_version"],
		"device_profile_matches_entry": True,
	}
	assert shim_qpm.get_service_status()["device_entry"] == report


def test_status_flags_an_edited_entry(shim_qpm, device_access_file):
	device_access_file.write_text(_device_access(num_qubits=54))

	assert shim_qpm.get_service_summary()["device_entry"]["file_changed"]


def test_status_flags_limits_changed_through_the_api(shim_qpm):
	shim_qpm.configure_device_profile(max_shots=5)

	report = shim_qpm.get_service_summary()["device_entry"]

	assert report["device_profile_matches_entry"] is False


def test_registration_keeps_the_entry_read_at_start(
		shim_qpm, device_access_file):
	device_access_file.write_text(_device_access(num_qubits=54))

	assert shim_qpm.query()["properties"]["num_qubits"] == 20


def test_an_entry_edited_mid_read_is_read_again(
		device_access_file, monkeypatch):
	resolve = descriptors.resolve_descriptor
	edits = [_device_access(num_qubits=54)]

	def resolve_then_edit():
		resolved = resolve()
		if edits:
			device_access_file.write_text(edits.pop())
		return resolved
	monkeypatch.setattr(descriptors, "resolve_descriptor", resolve_then_edit)

	entry = device_entry.read_device_entry()

	assert entry.descriptor["num_qubits"] == 54
	assert entry.sha256 == _sha256(device_access_file)


def test_reload_applies_a_new_url_and_shot_cap(shim_qpm, device_access_file):
	device_access_file.write_text(
		_device_access(url=SECOND_URL, max_shots=50))

	result = _reload(shim_qpm)

	assert result["applied"] is True
	assert result["changed"] == ["max_shots", "url"]
	assert _driver(shim_qpm)._descriptor["url"] == SECOND_URL
	profile = shim_qpm.get_device_profile()["device_profile"]
	assert profile["max_shots"] == 50
	assert result["device_entry"]["file_changed"] is False
	assert result["device_entry"]["device_profile_matches_entry"] is True


def test_reload_keeps_job_records(shim_qpm, device_access_file):
	_driver(shim_qpm)._jobs.put({"cid": CID, "id": "job-1"})
	device_access_file.write_text(_device_access(url=SECOND_URL))

	_reload(shim_qpm)

	assert _driver(shim_qpm).get_task_timing(CID)["job_id"] == "job-1"


def test_reload_restores_limits_changed_through_the_api(shim_qpm):
	shim_qpm.configure_device_profile(max_shots=5)

	result = _reload(shim_qpm)

	assert result["changed"] == []
	assert shim_qpm.get_device_profile()["device_profile"]["max_shots"] == 1000


def test_reload_keeps_the_admission_policy(shim_qpm, device_access_file):
	device_access_file.write_text(_device_access(max_shots=500))

	_reload(shim_qpm)

	admission = shim_qpm.controller.admission_context
	device_id = shim_qpm.controller.device_profile["device_id"]
	assert admission.profiles[-1]["max_shots"] == 500
	assert admission.policies[device_id] == "unlimited"


def test_a_limit_change_through_the_api_keeps_the_admission_policy(shim_qpm):
	shim_qpm.configure_device_profile(max_shots=5)

	admission = shim_qpm.controller.admission_context
	device_id = shim_qpm.controller.device_profile["device_id"]
	assert admission.policies[device_id] == "unlimited"


def test_reload_refuses_a_provider_change(shim_qpm, device_access_file):
	device_access_file.write_text(
		_device_access(provider="pasqal", url=SECOND_URL))

	result = _reload(shim_qpm)

	assert result["applied"] is False
	assert result["restart_required"] == ["provider"]
	assert _driver(shim_qpm)._descriptor["url"] == FIRST_URL
	assert device_entry.process_device_entry().descriptor["url"] == FIRST_URL


def test_reload_refuses_a_bad_entry(shim_qpm, device_access_file):
	device_access_file.write_text(_device_access(
		url=SECOND_URL, max_concurrent_jobs="two"))

	with pytest.raises(DEFwExecutionError, match="max-concurrent-jobs"):
		_reload(shim_qpm)

	assert device_entry.process_device_entry().descriptor["url"] == FIRST_URL
	assert _driver(shim_qpm)._descriptor["url"] == FIRST_URL


def test_reload_applies_nothing_when_admission_refuses_the_limits(
		shim_qpm, device_access_file, monkeypatch):
	def refuse(profile):
		raise RuntimeError("device has active reservations")

	monkeypatch.setattr(
		shim_qpm.controller.admission_context, "register_device_profile", refuse)
	device_access_file.write_text(_device_access(url=SECOND_URL, max_shots=500))

	with pytest.raises(RuntimeError, match="active reservations"):
		_reload(shim_qpm)

	assert device_entry.process_device_entry().descriptor["url"] == FIRST_URL
	assert _driver(shim_qpm)._descriptor["url"] == FIRST_URL
	assert shim_qpm.controller.device_profile["max_shots"] == 1000


def test_reload_reregisters_a_changed_entry(shim_qpm, device_access_file):
	refreshes = []
	device_access_file.write_text(_device_access(num_qubits=54))

	_reload(shim_qpm, refreshes)

	assert refreshes == [True]
	assert shim_qpm.query()["properties"]["num_qubits"] == 54


def test_reload_leaves_registration_alone_when_nothing_changed(shim_qpm):
	refreshes = []

	_reload(shim_qpm, refreshes)

	assert refreshes == []


def test_a_reload_request_reloads_the_running_qpm(
		shim_qpm, device_access_file, tmp_path, monkeypatch):
	monkeypatch.setattr(util_qpm, "running_qpm", shim_qpm)
	reload_device_entry = device_reload.reload_device_entry
	monkeypatch.setattr(
		device_reload, "reload_device_entry",
		lambda qpm, refresh_registration=None: reload_device_entry(qpm))
	device_access_file.write_text(_device_access(url=SECOND_URL))
	(tmp_path / service_requests.RELOAD_REQUEST_NAME).write_text("request-7")

	assert service_requests.handle_reload_request(tmp_path)

	result = json.loads(
		(tmp_path / service_requests.RELOAD_RESULT_NAME).read_text())
	assert result["request_id"] == "request-7"
	assert result["changed"] == ["url"]
	assert _driver(shim_qpm)._descriptor["url"] == SECOND_URL
	assert not (tmp_path / service_requests.RELOAD_REQUEST_NAME).exists()


class _DrainingQPM:
	def __init__(self):
		self.shutdowns = []

	def shutdown(self, **request):
		self.shutdowns.append(request)


def test_a_drain_request_shuts_the_qpm_down_gracefully(tmp_path, monkeypatch):
	qpm = _DrainingQPM()
	monkeypatch.setattr(util_qpm, "running_qpm", qpm)
	(tmp_path / service_requests.DRAIN_REQUEST_NAME).write_text("30")

	assert service_requests.handle_drain_request(tmp_path)

	assert qpm.shutdowns == [{
		"mode": "graceful",
		"timeout_s": 30.0,
		"reason": service_requests.DRAIN_REASON,
	}]


def _request_file_names(module):
	return (
		module.RELOAD_REQUEST_NAME,
		module.RELOAD_RESULT_NAME,
		module.DRAIN_REQUEST_NAME,
	)


def test_the_service_plane_writes_the_request_files_the_qpm_reads():
	spec = importlib.util.spec_from_file_location(
		"service_plane_requests", SERVICE_PLANE_REQUESTS)
	service_plane_requests = importlib.util.module_from_spec(spec)
	spec.loader.exec_module(service_plane_requests)

	assert _request_file_names(service_plane_requests) == (
		_request_file_names(service_requests))
