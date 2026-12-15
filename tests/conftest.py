"""
The suite runs with telemetry off, whatever the environment says.

Inside the reference cluster every container carries QFW_TELEMETRY and the
collector's address, so a test that builds a backend or starts a QPM would
configure telemetry from them and report its fixture failures to the live
collector as if they were jobs. Tests that want telemetry adopt a recording
provider through qfw_telemetry.use_providers, which ignores the profile in
the environment.
"""
import os
import sys

import pytest

# Every telemetry setting shares this prefix, so clearing by prefix keeps the
# guard whole as settings are added. A fixed list missed QFW_TELEMETRY_LOGS.
_TELEMETRY_PREFIX = "QFW_TELEMETRY"


@pytest.fixture(autouse=True, scope="session")
def _telemetry_off_for_the_suite():
	saved = {name: os.environ.pop(name) for name in list(os.environ)
		if name.startswith(_TELEMETRY_PREFIX)}
	os.environ["QFW_TELEMETRY"] = "off"
	try:
		yield
	finally:
		os.environ.pop("QFW_TELEMETRY", None)
		os.environ.update(saved)


@pytest.fixture(autouse=True)
def _each_test_reads_its_own_device_entry():
	yield
	device_entry = sys.modules.get("svc_lib_qpm.device_entry")
	if device_entry is not None:
		device_entry.forget_process_device_entry()
