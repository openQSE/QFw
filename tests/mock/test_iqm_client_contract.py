import sys
import types

import pytest

from defw_exception import DEFwExecutionError
from svc_iqm_qpm import util_iqm


def install_iqm_client_module(monkeypatch, client_type):
	iqm_package = types.ModuleType("iqm")
	iqm_package.__path__ = []
	client_module = types.ModuleType("iqm.iqm_client")
	client_module.IQMClient = client_type
	monkeypatch.setitem(sys.modules, "iqm", iqm_package)
	monkeypatch.setitem(sys.modules, "iqm.iqm_client", client_module)


def test_iqm_client_contract_accepts_required_version(monkeypatch):
	class FakeIQMClient:
		pass

	monkeypatch.setattr(
		util_iqm, "package_version",
		lambda package: util_iqm.REQUIRED_IQM_CLIENT_VERSION)
	install_iqm_client_module(monkeypatch, FakeIQMClient)

	assert util_iqm.load_iqm_client_module() is FakeIQMClient


def test_iqm_client_contract_rejects_other_version(monkeypatch):
	monkeypatch.setattr(util_iqm, "package_version", lambda package: "28.0.0")

	with pytest.raises(DEFwExecutionError) as exc_info:
		util_iqm.load_iqm_client_module()

	assert "unsupported iqm-client version 28.0.0" in str(exc_info.value)
	assert "iqm-client==34.0.1" in str(exc_info.value)


def test_iqm_client_contract_rejects_missing_package(monkeypatch):
	def missing_package(package):
		raise util_iqm.PackageNotFoundError(package)

	monkeypatch.setattr(util_iqm, "package_version", missing_package)

	with pytest.raises(DEFwExecutionError) as exc_info:
		util_iqm.load_iqm_client_module()

	assert "iqm-client is not installed" in str(exc_info.value)
	assert "iqm-client==34.0.1" in str(exc_info.value)


def test_iqm_service_checks_contract_during_initialization(monkeypatch):
	class FakeIQMClient:
		pass

	loads = []

	def load_client():
		loads.append(True)
		return FakeIQMClient

	monkeypatch.setattr(util_iqm, "load_iqm_client_module", load_client)

	service = util_iqm.IQMServiceClient()

	assert loads == [True]
	assert service._client_type is FakeIQMClient


def test_iqm_client_creation_uses_required_api():
	created = {}

	class FakeIQMClient:
		def __init__(self, url, *, token, quantum_computer):
			created.update({
				"url": url,
				"token": token,
				"quantum_computer": quantum_computer,
			})

	util_iqm.create_iqm_client(FakeIQMClient, {
		"url": "https://iqm.invalid",
		"api_key": "protected-token",
		"quantum_computer": "qpu-1",
	})

	assert created == {
		"url": "https://iqm.invalid",
		"token": "protected-token",
		"quantum_computer": "qpu-1",
	}


def test_iqm_clients_are_owned_by_reservation(monkeypatch):
	class FakeIQMClient:
		def __init__(self, *args, **kwargs):
			self.closed = False

		def close(self):
			self.closed = True

	monkeypatch.setattr(
		util_iqm, "load_iqm_client_module", lambda: FakeIQMClient)
	monkeypatch.setattr(
		util_iqm, "load_iqm_service_config", lambda credential=None: {
			"url": "https://iqm.invalid",
			"api_key": credential["api_key"],
			"quantum_computer": "qpu-1",
			"user": "alice",
		})
	service = util_iqm.IQMServiceClient()
	credential = {"api_key": "shared-key"}
	client_a = service.client(dict(credential, reservation_id="41"))
	client_b = service.client(dict(credential, reservation_id="42"))

	assert client_a is not client_b
	assert service.evict_reservation("41") is True
	assert client_a.closed is True
	assert client_b.closed is False
	assert ("reservation", "42") in service._clients


def test_native_iqm_metadata_uses_the_reservation_client(monkeypatch):
	from svc_iqm_qpm.svc_qpm import QPM
	from svc_iqm_qpm.svc_qrc import QRC

	requests = []

	class FakeIQMClient:
		def __init__(self, url, *, token, quantum_computer):
			assert token == "reservation-key"

		def get_static_quantum_architecture(self):
			requests.append("static")
			return {}

		def get_dynamic_quantum_architecture(self, calibration_set_id):
			requests.append("dynamic")
			return {"qubits": ["QB1", "QB2"]}

		def get_calibration_set(self, calibration_set_id):
			requests.append("calibration")
			return {}

		def get_quality_metric_set(self, calibration_set_id):
			requests.append("quality")
			return {}

	def reservation_config(credential=None):
		assert credential == {"reservation_id": 41, "api_key": "reservation-key"}
		return {
			"url": "https://iqm.invalid", "api_key": credential["api_key"],
			"quantum_computer": "qpu-1", "user": "alice",
		}

	monkeypatch.setattr(util_iqm, "load_iqm_client_module", lambda: FakeIQMClient)
	monkeypatch.setattr(util_iqm, "load_iqm_service_config", reservation_config)
	monkeypatch.setattr(util_iqm.IQMServiceClient, "normalize_qhw",
			   lambda self, kind, raw: raw)
	qpm = QPM.__new__(QPM)
	qpm.qrc = QRC(start=False)
	qpm.controller = types.SimpleNamespace(
		validate_reservation_for_context=lambda context: None,
		provider_credential_for_reservation=lambda reservation_id, operation: {
			"secret": {"api_key": "reservation-key"},
		},
	)

	assert qpm.get_backend_info(reservation_id="41")["active_qubits"] == [
		"QB1", "QB2"]
	qpm.get_device_info(reservation_id="41")
	qpm.get_dynamic_backend_info(reservation_id="41")
	qpm.get_calibration_snapshot(reservation_id="41")
	qpm.get_coupling_graph(reservation_id="41")

	assert requests == [
		"static", "dynamic", "static", "dynamic", "dynamic",
		"dynamic", "calibration", "quality", "static", "dynamic",
	]
	assert list(qpm.qrc.iqm._clients) == [("reservation", "41")]
