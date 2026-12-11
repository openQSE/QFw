from .svc_qpm import QPM
import defw
import util.qpm.startup as qpm_startup
from util.circuit_payload import qiskit_circuit_formats

SERVICE_NAME = 'QPM'
SERVICE_DESC = 'Quantum Platform Manager (QRMI/QDMI shim)'

# This is used by the infrastructure to display information about
# the service module. The name is also used as a key through out the
# infrastructure. Without it the service module will not load.
svc_info = {
	'name': SERVICE_NAME,
	'module': __name__,
	'description': SERVICE_DESC,
	'version': 1.0,
	'instance_mode': 'singleton',
	'properties': {
		'provider': 'shim',
		'num_qubits': 20,
	}
}

# This is used by the infrastructure to define all the service classes.
# Each class should be a separate service. Each class should implement the
# following methods:
#	query()
#	reserve()
#	release()
service_classes = [QPM]


def initialize():
	from .device_entry import process_device_entry
	provider = process_device_entry().descriptor.get("provider")
	if str(provider or "").lower() != "pasqal":
		# Qiskit's mimalloc must first load on the persistent startup thread
		# before registration/RPC workers can import it (QFw #179).
		qiskit_circuit_formats()
	qpm_startup.initialize_qpm_service(
		defw,
		"Shim QPM Initialized Successfully",
		reload_device_entry=_reload_device_entry_without_a_qpm,
	)


def _reload_device_entry_without_a_qpm():
	from .reload import reload_device_entry
	return reload_device_entry(
		refresh_registration=qpm_startup.refresh_directory_registration)


def uninitialize():
	qpm_startup.uninitialize_qpm_service("Shim QPM shutdown")
