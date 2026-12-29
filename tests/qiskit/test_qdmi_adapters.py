# Exercise the Qiskit adapters of the IQM, Amazon Braket, and IBM QDMI devices
# through QFw with a local simulator.
import pathlib
import sys
import types

import pytest

from amazon.braket.qdmi.constants import JobParameter, SessionParameter
from ibm.qdmi.constants import SessionParameter as IbmSessionParameter
from mqt.core.qdmi import builtin_driver


@pytest.fixture
def profile_for(monkeypatch):
	# Load the profiles without starting QPM services or importing DEFw.
	services = pathlib.Path(__file__).resolve().parents[2] / "services"
	for name, path in (
			("svc_lib_qpm", services / "svc_lib_qpm"),
			("svc_lib_qpm.drivers", services / "svc_lib_qpm/drivers")):
		if name not in sys.modules:
			package = types.ModuleType(name)
			package.__path__ = [str(path)]
			monkeypatch.setitem(sys.modules, name, package)
	from svc_lib_qpm.drivers.qdmi_profiles import profile_for
	return profile_for


@pytest.mark.parametrize("provider", ["iqm", "aws", "ibm"])
def test_repeated_backend_construction_keeps_separate_sessions(monkeypatch, provider, profile_for):
	opened = []
	devices = []
	open_local = builtin_driver.open_device

	def open_device(device_id, **kwargs):
		device = open_local("mqt.ddsim.default")
		opened.append((device_id, kwargs))
		devices.append(device)
		return device

	monkeypatch.setattr(builtin_driver, "open_device", open_device)
	if provider == "iqm":
		monkeypatch.delenv("IQM_TOKENS_FILE", raising=False)
		monkeypatch.delenv("IQM_QUANTUM_COMPUTER", raising=False)
		profile = profile_for({"provider": "iqm", "provider_device_id": "default"})
		backends = [profile.open_backend(profile.access({"url": "https://qc.example.org", "token": token}))
			for token in ["alice", "bob", "alice"]]
		assert [kwargs["token"] for _, kwargs in opened] == ["alice", "bob", "alice"]
		assert all(kwargs["backend"] == "default" for _, kwargs in opened)
	elif provider == "aws":
		arn = "arn:aws:braket:::device/quantum-simulator/amazon/sv1"
		reservation = "arn:aws:braket:us-east-1:123:reservation/r1"
		profile = profile_for({"provider": "aws", "provider_device_id": arn,
			"reservation_arn": reservation, "s3_results_uri": "s3://results/qfw/sv1"})
		backends = [profile.open_backend(profile.access()) for _ in range(3)]
		assert all(kwargs["backend"] == arn and kwargs["custom_parameters"] == {
			SessionParameter.RESERVATION_ARN: reservation} for _, kwargs in opened)
		assert profile.job_kwargs({}) == {
			"custom_parameters": {JobParameter.OUTPUT_S3_URI: "s3://results/qfw/sv1"}}
	elif provider == "ibm":
		monkeypatch.setenv("IBM_QUANTUM_API_KEY", "ambient-key")
		monkeypatch.setenv("IBM_QUANTUM_INSTANCE_CRN", "ambient-instance")
		monkeypatch.setenv("IBM_QUANTUM_BACKEND", "ambient-backend")
		monkeypatch.setenv("QFW_IBM_IAM_ENDPOINT", "https://iam.example.org")
		profile = profile_for({"provider": "ibm", "provider_device_id": "ibm_test"})
		logins = [("alice", "first"), ("bob", "second"), ("alice", "first")]
		backends = [profile.open_backend(profile.access({
			"api_key": token, "service_crn": instance, "url": "https://qc.example.org/api"}))
			for token, instance in logins]
		for (device_id, kwargs), (token, instance) in zip(opened, logins):
			assert device_id == "ibm.default"
			assert kwargs["token"] == token
			assert kwargs["backend"] == "ibm_test"
			assert kwargs["custom_parameters"] == {IbmSessionParameter.INSTANCE_CRN: instance}
			assert kwargs["base_url"] == "https://qc.example.org/api"
			assert kwargs["auth_url"] == "https://iam.example.org/identity/token"
	assert [backend.device for backend in backends] == devices
	assert len({id(device) for device in devices}) == 3
	assert len({device_id for device_id, _ in opened}) == 1
