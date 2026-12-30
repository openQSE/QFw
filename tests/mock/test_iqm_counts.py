# The counts of an IQM job, keyed by classical bit.
#
# IQM joins the bits of an outcome in the order of the measurement_keys it
# sends along, the first one leftmost, and the device orders them as the
# circuit measures. QFw passed the outcomes on without reading the names, so a
# circuit that measures its bits in order came out reversed. Bell and GHZ
# states and one-bit circuits cannot show that. tests/qiskit covers the
# circuits that IQM's own serializer and transpiler build.

import itertools
import json
import sys
import types

import pytest

from defw_exception import DEFwExecutionError
from svc_iqm_qpm import util_iqm
from svc_lib_qpm.drivers import qdmi_profiles
from svc_lib_qpm.drivers.qdmi_profiles import IqmQdmiProfile
from svc_lib_qpm.drivers.qrmi_driver import QrmiDriver
from tests.mock.fakes import fake_iqm_circuit
from util import iqm_transcode
from util.iqm_transcode import CLASSICAL_BITS, counts_by_classical_bit


# What the 20-qubit device at ORNL answered on 2026-12-30 to the asymmetric
# circuit of examples/tests/test_shim_smoke.py: X on qubit 0, measured into
# bit 2, between the measurements into bits 0 and 1. Only "100" is right.
ORNL_COUNTS = [{
	"counts": {"000": 2, "010": 96, "110": 2},
	"measurement_keys": ["c_3_0_0", "c_3_0_2", "c_3_0_1"],
}]
ORNL_RIGHT = {"000": 2, "100": 96, "101": 2}


def _asymmetric():
	return fake_iqm_circuit(
		[["c_3_0_0", [0]], ["c_3_0_2", [2]], ["c_3_0_1", [1]]], 3)


def _counts(keys, counts):
	return [{"measurement_keys": list(keys), "counts": counts}]


# --- the rule itself ---------------------------------------------------------

def test_the_answer_of_the_device_reads_as_qiskit_would_say_it():
	assert counts_by_classical_bit(ORNL_COUNTS, _asymmetric()) == ORNL_RIGHT


@pytest.mark.parametrize("order", list(itertools.permutations([0, 1, 2])))
def test_the_order_of_the_device_does_not_matter(order):
	# Bit 0 is 1, bit 1 is 0 and bit 2 is 1, in every order of the names.
	outcome = "".join("101"[bit] for bit in order)
	keys = [f"c_3_0_{bit}" for bit in order]

	assert counts_by_classical_bit(
		_counts(keys, {outcome: 5}), _asymmetric()) == {"101": 5}
	outcome = "".join("100"[bit] for bit in order)
	assert counts_by_classical_bit(
		_counts(keys, {outcome: 5}), _asymmetric()) == {"001": 5}


def test_a_bit_that_nothing_measures_reads_0():
	circuit = fake_iqm_circuit([["c_4_0_2", [2]]], 4)

	assert counts_by_classical_bit(
		_counts(["c_4_0_2"], {"1": 7, "0": 3}), circuit) == {
			"0100": 7, "0000": 3}


def test_one_measurement_may_hold_several_qubits():
	circuit = fake_iqm_circuit([["b0", [2]], ["m", [0, 1]]], 3)

	assert counts_by_classical_bit(
		_counts(["m", "b0"], {"100": 4}), circuit) == {"001": 4}


@pytest.mark.parametrize("nothing", [None, [], {}])
def test_no_counts_stay_no_counts(nothing):
	assert counts_by_classical_bit(nothing, _asymmetric()) == {}


@pytest.mark.parametrize("answer, message", [
	([{"counts": {"010": 1}}], "without measurement_keys"),
	(_counts(["c_3_0_0", "c_3_0_2"], {"01": 1}), "the circuit has"),
	(_counts(["c_3_0_0", "c_3_0_2", "d_1_1_0"], {"010": 1}),
	 "the circuit has"),
	(_counts(["c_3_0_0", "c_3_0_2", "c_3_0_2"], {"010": 1}),
	 "the circuit has"),
	(_counts(["c_3_0_0", "c_3_0_2", "c_3_0_1"], {"01": 1}),
	 "measures 3 bits"),
	(ORNL_COUNTS * 2, "2 circuits"),
])
def test_an_answer_that_does_not_fit_the_circuit_is_an_error(answer, message):
	# Counts with their bits in the wrong place look like good ones.
	with pytest.raises(DEFwExecutionError, match=message):
		counts_by_classical_bit(answer, _asymmetric())


# --- the manual translation --------------------------------------------------

def _translate(monkeypatch, *statements):
	def record(**fields):
		return types.SimpleNamespace(**fields)

	monkeypatch.setattr(
		iqm_transcode, "load_iqm_pulse_module", lambda: (record, record))
	return iqm_transcode.build_manual_iqm_circuit(
		"OPENQASM 2.0;\n" + ";\n".join(statements) + ";\n",
		{"qubits": ["QB1", "QB2", "QB3"]}, None)


def test_the_manual_translation_says_which_bits_it_measures(monkeypatch):
	circuit = _translate(
		monkeypatch, "qreg q[3]", "creg a[2]", "creg b[2]",
		"x q[0]", "measure q[0] -> b[1]", "measure q[2] -> a[0]")

	# Register b comes after the two bits of a.
	assert circuit.metadata[CLASSICAL_BITS] == {
		"width": 4, "keys": [["b1", [3]], ["a0", [0]]]}
	assert counts_by_classical_bit(
		_counts(["b1", "a0"], {"10": 9}), circuit) == {"1000": 9}


def test_the_manual_translation_measures_a_whole_register(monkeypatch):
	circuit = _translate(
		monkeypatch, "qreg q[3]", "creg c[3]", "x q[0]", "measure q -> c")

	assert circuit.metadata[CLASSICAL_BITS] == {
		"width": 3, "keys": [["m", [0, 1, 2]]]}
	assert counts_by_classical_bit(
		_counts(["m"], {"100": 9}), circuit) == {"001": 9}


@pytest.mark.parametrize("measurement, message", [
	("measure q[0] -> d", "unknown OpenQASM classical reference d"),
	("measure q[0] -> c[2]", r"unknown OpenQASM classical reference c\[2\]"),
	("measure q -> c", "3 qubits into 2 classical bits"),
])
def test_the_manual_translation_refuses_bits_that_do_not_exist(
		monkeypatch, measurement, message):
	with pytest.raises(DEFwExecutionError, match=message):
		_translate(monkeypatch, "qreg q[3]", "creg c[2]", measurement)


# --- the three ways to a device ----------------------------------------------

def _normalize_result(raw, device_id=None, include_raw=False):
	# As qhw-iqm does it: the outcomes as they come.
	return {
		"result": {"counts": raw["measurement_counts"][0]["counts"]},
		"extensions": {"iqm.v1": {
			"measurement_counts": raw["measurement_counts"]}}}


@pytest.fixture
def iqm(monkeypatch):
	module = types.ModuleType("qhw_iqm")
	module.normalize_result = _normalize_result
	for name in ("device", "coupling", "calibration"):
		setattr(module, f"normalize_{name}", None)
	monkeypatch.setitem(sys.modules, "qhw_iqm", module)
	monkeypatch.setattr(
		iqm_transcode, "build_iqm_circuit", lambda *a, **k: _asymmetric())
	monkeypatch.setattr(
		util_iqm, "build_iqm_circuit", lambda *a, **k: _asymmetric())


def _source():
	return types.SimpleNamespace(
		info={"qasm": "OPENQASM 2.0;", "num_shots": 100},
		get_cid=lambda: "cid-1")


def test_the_qrmi_path_keys_by_classical_bit(monkeypatch, iqm):
	monkeypatch.setitem(sys.modules, "qrmi", types.SimpleNamespace(
		Payload=types.SimpleNamespace(IQMServer=lambda **fields: fields)))
	driver = QrmiDriver({"provider": "iqm", "id": "ornl-iqm-20q"})
	driver._target = lambda credential=None: {}
	driver._build_iqmjson = lambda *a: ("{}", {})
	driver._run_sampler_payload = lambda payload, source: (
		{"measurement_counts": json.loads(json.dumps(ORNL_COUNTS))},
		{"id": "job-1"})

	record = driver.run_circuit(_source())

	assert record["result"]["counts"] == ORNL_RIGHT
	# What the device said stays in the record.
	assert record["extensions"]["iqm.v1"]["measurement_counts"] == ORNL_COUNTS


def test_the_native_path_keys_by_classical_bit(monkeypatch, iqm):
	job = types.SimpleNamespace(
		job_id="job-1", data={},
		wait_for_completion=lambda timeout_secs: "completed")
	client = types.SimpleNamespace(
		create_run_request=lambda *a, **k: {},
		submit_run_request=lambda *a, **k: job,
		get_job_measurement_counts=lambda job_id: ORNL_COUNTS)
	monkeypatch.setattr(util_iqm, "load_iqm_client_module", lambda: None)
	service = util_iqm.IQMServiceClient()
	service.client = lambda credential=None: client
	service.get_dynamic_architecture = lambda *a, **k: {}

	result = service.run_circuit(_source())

	assert result["counts"] == ORNL_RIGHT
	record = result["qhw_result"]
	assert record["result"]["counts"] == ORNL_RIGHT
	assert record["extensions"]["iqm.v1"]["measurement_counts"] == ORNL_COUNTS


def test_the_qdmi_path_keys_by_classical_bit(monkeypatch, iqm):
	# The device library puts the bits in the order of the program and then
	# turns the outcome around.
	monkeypatch.setattr(
		qdmi_profiles.qdmi_normalize, "extract_topology", lambda device: {})
	monkeypatch.setattr(
		qdmi_profiles.qdmi_normalize, "_calibration_set_id",
		lambda device, slot: None)
	monkeypatch.setattr(
		qdmi_profiles, "iqm_architecture", lambda topology, calibration: {})
	profile = IqmQdmiProfile({"provider": "iqm"})
	driver = types.SimpleNamespace(_serialize_program=lambda circuit: "{}")

	program, form, measurement = profile.encode(
		driver, "OPENQASM 2.0;", {}, types.SimpleNamespace(device=None))

	assert (program, form) == ("{}", "IQM_JSON")
	turned = {
		outcome[::-1]: count
		for outcome, count in ORNL_COUNTS[0]["counts"].items()}
	assert profile.result_counts(turned, measurement) == ORNL_RIGHT
