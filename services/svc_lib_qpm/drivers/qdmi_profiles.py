# QFw settings and policy for the MQT Core-backed provider adapters.
# Imports stay lazy so services can start without a live device or credentials.

from . import qdmi_normalize
from .login import resolve_login
from .provider_profile import ProviderProfile
from defw_exception import DEFwExecutionError
import os

DEFAULT_PROVIDER = "iqm"
DEFAULT_TIMEOUT_SECONDS = 300.0

# The one implementation name iqm_architecture gives every gate. QDMI does not
# report IQM's implementation names, and only metrics lookups use them.
IQM_IMPLEMENTATION = "qdmi"


def iqm_architecture(topology, calibration_set_id):
	# The IQM dynamic quantum architecture rebuilt from QDMI topology, for
	# util.iqm_transcode to transpile against. The IQM QDMI device takes
	# operation names and loci from the native gate definitions. Each gate
	# gets one implementation for all its loci. The server runs its default.
	#
	# What cannot be rebuilt gets the bare qubit list instead, which
	# build_iqm_circuit can only serialize from, so only an already-native
	# circuit runs:
	#   - no calibration set id, which the architecture requires;
	#   - no measure gate, without which IQMBackendBase raises a KeyError
	#     rather than a DEFwExecutionError the caller would fall back on;
	#   - a locus naming a component that is not a qubit. That is a
	#     computational resonator, and QDMI does not say which sites are
	#     resonators, so a device with them is not modeled here.
	qubits = [str(qubit) for qubit in topology.get("qubits") or []]
	bare = {"qubits": qubits}
	operations = topology.get("operations") or {}
	if not calibration_set_id or not operations.get("measure"):
		return bare
	known = set(qubits)
	gates = {}
	for name, loci in operations.items():
		loci = [[str(component) for component in locus]
			for locus in loci or [] if locus]
		if not loci:
			continue
		if any(component not in known
		       for locus in loci for component in locus):
			return bare
		gates[name] = {
			"implementations": {IQM_IMPLEMENTATION: {"loci": loci}},
			"default_implementation": IQM_IMPLEMENTATION,
			"override_default_implementation": {},
		}
	return {
		"calibration_set_id": str(calibration_set_id),
		"qubits": qubits,
		"computational_resonators": [],
		"gates": gates,
	}


def _encode_qasm(circuit, backend, program_format):
	from mqt.core.mlir import TargetEnvironment, serialize_program
	from qiskit import transpile
	circuit = backend._preprocess_circuit(circuit)
	environment = TargetEnvironment.from_device(
		backend.device, program_format=program_format)
	# Keep physical qubits and measurements in place for native circuits.
	# Serialization rejects unsupported operations and placements.
	try:
		program = serialize_program(circuit, target=environment)
	except ValueError:
		circuit = transpile(circuit, backend=backend, optimization_level=1)
		program = serialize_program(circuit, target=environment)
	return program.payload, program.program_format.name, program


class QdmiProfile(ProviderProfile):
	# The package that supplies the device library, named in import errors.
	requires = "a QDMI device library"
	# The QDMI device-property CUSTOM slot that carries the provider's
	# calibration set identifier, as a mqt.core.qdmi.CustomProperty attribute
	# name, or None when the provider publishes none. qdmi_normalize reads
	# it; a wrong slot would read some other vendor-defined value as an id.
	calibration_set_slot = None

	def open_backend(self, access):
		"""Open the provider's MQT Core QDMI backend."""
		raise NotImplementedError

	def describe(self, access):
		# What to log once the session is open.
		return access.get("backend") or access.get("base_url")

	def backend_info(self, device):
		return None

	def circuit_source(self, info):
		from util.circuit_payload import qiskit_input
		return qiskit_input(info)

	def encode(self, driver, source, info, backend):
		"""Encode a circuit for the device library.

		Returns (program, program_format, measurement): the program as the
		library takes it, the mqt.core.qdmi.ProgramFormat member NAME (the
		driver resolves it, so this needs no mqt.core), and whatever
		result_counts needs to key the histogram back onto the circuit, or
		None when the library's keys already match.
		"""
		raise NotImplementedError

	def job_kwargs(self, info):
		# Extra keyword arguments for Device.submit_job.
		return {}

	def check_shots(self, shots):
		# Enforce the device's shot cap before a provider job exists.
		cap = self._descriptor.get("max_shots")
		if cap not in (None, "") and int(shots) > int(cap):
			raise DEFwExecutionError(
				f"{shots} shots is over the {cap}-shot cap for device "
				f"{self._descriptor.get('id')!r} (max-shots in device-access config)")

	def timeout_seconds(self, info):
		# A client timeout overrides the device's wait before cancellation.
		default = self._descriptor.get("job_timeout_seconds")
		if default in (None, ""):
			default = DEFAULT_TIMEOUT_SECONDS
		return float(info.get("timeout", default))

	def result_counts(self, counts, measurement):
		if measurement is None:
			return counts
		from mqt.core.mlir import decode_counts
		return decode_counts(counts, measurement.result_width,
			sum(counts.values()), measurement.result_layout)


class IqmQdmiProfile(QdmiProfile):
	provider = "iqm"
	requires = "iqm-qdmi"
	# The IQM QDMI device publishes the active calibration set's UUID in CUSTOM1,
	# verified equal to QRMI's dynamic_quantum_architecture.calibration_set_id
	# on the same q20.
	calibration_set_slot = "CUSTOM1"

	def access(self, credential=None):
		# Resolve connection settings for the QDMI device, in the order the
		# QRMI driver uses (QrmiDriver._access). The reservation's credential
		# comes first: the service runs as one account for every user, so
		# anything else would open the session as the service's account.
		# Then the env vars the native svc_iqm_qpm honors, then the shared
		# device-access config, resolved for the credential's user.
		provider = self._descriptor.get("provider", DEFAULT_PROVIDER)
		login = resolve_login(
			self._descriptor, credential, provider,
			lambda login: not (login["base_url"] and login["token"]),
			"QDMI driver could not resolve device access for provider "
			f"{provider!r}: set QFW_QC_URL/QFW_API_KEY or configure device "
			"access")
		base_url = login["base_url"]
		token = login["token"]
		# The IQM QDMI device requires a base URL and token. Report missing
		# credentials before a query fails with a bad-session-state error.
		missing = []
		if not base_url:
			missing.append("base URL (QFW_QC_URL or device-access url)")
		if not token:
			missing.append("API token (QFW_API_KEY or device-access api_key)")
		if missing:
			raise DEFwExecutionError(
				"QDMI driver cannot open a device session without " +
				" and ".join(missing))
		# Strip trailing slashes so URL construction can't produce "//" (the
		# IQM server rejects a doubled slash); keeps the base URL canonical.
		base_url = base_url.rstrip("/")
		return {
			"base_url": base_url,
			"token": token,
			"backend": login["provider_device_id"] or login["device_id"],
		}

	def technology(self):
		# IQM builds superconducting processors; qhw_iqm records the same
		# family for the QRMI path, so the two device records agree.
		return "superconducting"

	def open_backend(self, access):
		# The IQM QDMI device also reads process-wide session defaults.
		for variable in ("IQM_TOKENS_FILE", "IQM_QUANTUM_COMPUTER"):
			if os.environ.get(variable):
				raise DEFwExecutionError(
					f"Unset {variable}. QFw binds access to the IQM QDMI device "
					"per reservation.")
		from iqm.qdmi.qiskit import IQMBackend
		return IQMBackend(**access)

	def encode(self, driver, source, info, backend):
		# The IQM QDMI device takes a single IQM_JSON circuit and builds
		# the run request with the shot count and calibration set. The QRMI
		# driver submits the whole run request.
		# The transcode needs the device's architecture to transpile a circuit
		# that is not already native, h and cx for instance. QDMI has no raw
		# dynamic-architecture dict like QRMI's target(), so it is rebuilt
		# from QDMI topology and the calibration set id (iqm_architecture).
		# Serialization stays a driver method, so a test can stand in for it.
		from util.iqm_transcode import CLASSICAL_BITS, build_iqm_circuit
		mapping = info.get("iqm_qubit_mapping") or info.get("qubit_mapping")
		device = backend.device
		topo = qdmi_normalize.extract_topology(device)
		dynamic = iqm_architecture(topo, qdmi_normalize._calibration_set_id(
			device, self.calibration_set_slot))
		iqm_circuit = build_iqm_circuit(source, dynamic, mapping)
		return (
			driver._serialize_program(iqm_circuit), "IQM_JSON",
			iqm_circuit.metadata[CLASSICAL_BITS])

	def result_counts(self, counts, measurement):
		# The device library puts the bits in the order in which the program
		# measures them, the first one rightmost, whatever order the server
		# used. That is Qiskit's order only for a circuit that measures all
		# its classical bits, and in order.
		from util.iqm_transcode import key_counts_by_classical_bit
		return key_counts_by_classical_bit(
			{outcome[::-1]: count for outcome, count in counts.items()},
			[key for key, _bits in measurement["keys"]], measurement)


class BraketQdmiProfile(QdmiProfile):
	provider = "aws"
	requires = "amazon-braket-qdmi"
	# The Amazon Braket QDMI device publishes no calibration set id.
	# CUSTOM1 holds the supportedOperations list (see util.braket_transcode).
	calibration_set_slot = None
	# The library's generic catalogue entry; it takes the ARN and Region from
	# the session. A concrete catalogue id (amazon.braket.sv1, ...) can be
	# named instead, through qdmi-device-id in device-access config.
	DEFAULT_QDMI_DEVICE_ID = "amazon.braket.default"
	ARN_PREFIX = "arn:aws:braket:"

	def access(self, credential=None):
		# Everything comes from the descriptor, so from device-access config,
		# and none of it is a secret. There is no token: the library
		# authenticates through the AWS SDK's default credential chain, and
		# QFw's entitlement credential provider decides who may use the
		# device without holding a key (util.qpm.credentials). So the
		# reservation's credential holds nothing a session opens with.
		arn = (
			self._descriptor.get("provider_device_id")
			or self._descriptor.get("provider-device-id"))
		if not arn or not str(arn).startswith(self.ARN_PREFIX):
			raise DEFwExecutionError(
				"The Amazon Braket QDMI device needs its device ARN as provider-device-id "
				f"in device-access config, got {arn!r}")
		return {
			"backend": str(arn),
			"qdmi_device_id": (
				self._descriptor.get("qdmi_device_id")
				or self.DEFAULT_QDMI_DEVICE_ID),
			"region": self._descriptor.get("aws_region") or None,
			"reservation_arn": self._descriptor.get("reservation_arn") or None,
		}

	def open_backend(self, access):
		from amazon.braket.qdmi.qiskit import AmazonBraketBackend
		return AmazonBraketBackend(
			device_id=access["qdmi_device_id"], device_arn=access["backend"],
			region=access.get("region"),
			reservation_arn=access.get("reservation_arn"))

	def encode(self, driver, source, info, backend):
		# Use the gate names the Amazon Braket QDMI device accepts. The
		# measurement map comes back so result_counts can key the histogram
		# onto the circuit's classical bits.
		from util.braket_transcode import to_braket_qasm3
		from util.iqm_transcode import load_qiskit_circuit
		circuit = load_qiskit_circuit(source)
		program, measurement = to_braket_qasm3(
			circuit, backend)
		return program, "QASM3", measurement

	def job_kwargs(self, info):
		# Jobs inherit the session's reservation ARN. The S3 destination
		# is a per-job setting, omitted for the default regional bucket.
		uri = self._descriptor.get("s3_results_uri")
		if not uri:
			return {}
		from amazon.braket.qdmi import job_parameters
		return {"custom_parameters": job_parameters(output_s3_uri=str(uri))}

	def result_counts(self, counts, measurement):
		from util.braket_transcode import remap_counts
		return remap_counts(counts, measurement)

	def technology(self):
		from util.braket_transcode import technology_for_arn
		return technology_for_arn(
			self._descriptor.get("provider_device_id")
			or self._descriptor.get("provider-device-id"))


class IbmQdmiProfile(QdmiProfile):
	provider = "ibm"
	requires = "ibm-qdmi"
	DEFAULT_QDMI_DEVICE_ID = "ibm.default"

	def access(self, credential=None):
		resource_type = (self._descriptor.get("resource_type")
			or self._descriptor.get("resource-type"))
		if resource_type and resource_type != "IBMQiskitRuntimeService":
			raise DEFwExecutionError(
				f"The IBM QDMI device cannot serve resource-type {resource_type!r}. "
				"Set libraries: [qrmi] in device-access config for this resource")
		env_crn = os.environ.get("QFW_IBM_SERVICE_CRN")
		descriptor_crn = self._descriptor.get("service_crn")

		def incomplete(login):
			return not (login["base_url"] and login["token"]
				and login["provider_device_id"]
				and (login["service_crn"] or env_crn or descriptor_crn))

		login = resolve_login(
			self._descriptor, credential, self.provider, incomplete,
			"Could not resolve access to the IBM QDMI device. Configure "
			"device access or QFW_QC_URL/QFW_API_KEY",
			extras=("service_crn",))
		base_url = login["base_url"]
		api_key = login["token"]
		backend_name = login["provider_device_id"]
		instance_crn = (
			(credential or {}).get("service_crn") or env_crn
			or login["service_crn"] or descriptor_crn)
		missing = [name for name, value in (
			("base URL", base_url), ("API key", api_key),
			("provider-device-id", backend_name),
			("service-crn", instance_crn)) if not value]
		if missing:
			raise DEFwExecutionError(
				"The IBM QDMI device requires " + ", ".join(missing))
		# Strip the QRMI URL suffix because the IBM QDMI device adds /v1.
		base_url = base_url.rstrip("/")
		if base_url.endswith("/v1"):
			base_url = base_url[:-3]
		auth_url = (os.environ.get("QFW_IBM_IAM_ENDPOINT")
			or self._descriptor.get("iam_endpoint"))
		if auth_url:
			auth_url = auth_url.rstrip("/")
			if not auth_url.endswith("/identity/token"):
				auth_url += "/identity/token"
		return {
			"qdmi_device_id": (self._descriptor.get("qdmi_device_id")
				or self.DEFAULT_QDMI_DEVICE_ID),
			"base_url": base_url, "api_key": api_key,
			"backend_name": backend_name, "instance_crn": instance_crn,
			"auth_url": auth_url,
		}

	def open_backend(self, access):
		from ibm.qdmi.qiskit import IBMBackend
		return IBMBackend(
			device_id=access["qdmi_device_id"],
			base_url=access["base_url"], api_key=access["api_key"],
			backend_name=access["backend_name"],
			instance_crn=access["instance_crn"], auth_url=access["auth_url"])

	def describe(self, access):
		return access.get("backend_name")

	def encode(self, driver, source, info, backend):
		from mqt.core.qdmi import ProgramFormat
		from util.iqm_transcode import load_qiskit_circuit
		circuit = load_qiskit_circuit(source)
		if circuit.parameters:
			raise DEFwExecutionError("The IBM QDMI device requires bound parameters")
		if [bit for register in circuit.cregs for bit in register] != circuit.clbits:
			raise DEFwExecutionError(
				"The IBM QDMI device requires classical registers that partition "
				"the classical bits in order")
		return _encode_qasm(circuit, backend, ProgramFormat.QASM3)

	def check_shots(self, shots):
		if shots <= 0:
			raise DEFwExecutionError("The IBM QDMI device requires a positive shot count")
		return super().check_shots(shots)

	def technology(self):
		return "superconducting"


class PasqalQdmiProfile(QdmiProfile):
	provider = "pasqal"
	requires = "pasqal-qdmi"
	DEFAULT_QDMI_DEVICE_ID = "pasqal.default"

	def access(self, credential=None):
		resource_type = self._descriptor.get("resource_type") or self._descriptor.get("resource-type")
		if resource_type and resource_type != "PasqalCloud":
			raise DEFwExecutionError(
				f"The Pasqal QDMI device cannot serve resource-type {resource_type!r}. "
				"Please use PasqalCloud.")
		login = resolve_login(
			self._descriptor, credential, self.provider,
			lambda login: False, "", extras=("project_id",))
		backend = login["provider_device_id"]
		if not backend:
			raise DEFwExecutionError(
				"The Pasqal QDMI device needs its backend type (e.g. EMU_FREE) "
				"as provider-device-id in device-access config")
		project = login["project_id"] or self._descriptor.get("project_id")
		return {
			"qdmi_device_id": self._descriptor.get("qdmi_device_id") or self.DEFAULT_QDMI_DEVICE_ID,
			"base_url": login["base_url"] or self._descriptor.get("url"),
			"token": login["token"],
			"backend": str(backend).upper(),
			"project_id": str(project) if project else None,
		}

	def open_backend(self, access):
		settings = dict(access)
		if settings.get("token"):
			for variable in ("PASQAL_EMAIL", "PASQAL_PASSWORD"):
				if os.environ.get(variable):
					raise DEFwExecutionError(
						f"Unset {variable}. The Pasqal QDMI device must not refresh "
						"a reservation token as the service account.")
			# Suppress native login-file fallback for reservation-bound tokens.
			settings["auth_file"] = os.devnull
		from pasqal.qdmi import PASQAL_QDMI_DEVICE_ID, open_device
		from types import SimpleNamespace
		device_id = settings.pop("qdmi_device_id", None) or PASQAL_QDMI_DEVICE_ID
		# The Pasqal QDMI device exposes a native Pulser interface.
		return SimpleNamespace(device=open_device(device_id, **settings))

	def backend_info(self, device):
		import json
		from mqt.core.qdmi import CustomProperty
		from .base_driver import pasqal_backend_info
		entries = json.loads(device.query_custom_property(CustomProperty.CUSTOM1, str))
		return pasqal_backend_info(device.name(), entries)

	def circuit_source(self, info):
		from util.circuit_payload import pulser_sequence
		return pulser_sequence(info)

	def encode(self, driver, source, info, backend):
		from pulser import Sequence
		try:
			sequence = Sequence.from_abstract_repr(source)
		except Exception as exc:
			raise DEFwExecutionError(f"invalid Pulser JSON for the Pasqal QDMI device: {exc}") from exc
		if sequence.is_parametrized() or sequence.is_register_mappable():
			raise DEFwExecutionError(
				"The Pasqal QDMI device requires bound variables and a mapped register")
		if not sequence.is_measured():
			raise DEFwExecutionError("The Pasqal QDMI device requires a measurement")
		return source, "CUSTOM1", None

	def check_shots(self, shots):
		if shots <= 0:
			raise DEFwExecutionError("The Pasqal QDMI device requires a positive shot count")
		return super().check_shots(shots)

	def result_counts(self, counts, measurement):
		# MQT Core puts atom zero on the right. Pulser uses insertion order.
		return {key[::-1]: value for key, value in counts.items()}

	def technology(self):
		return "neutral-atom"


class MqvQdmiProfile(QdmiProfile):
	"""Access the Munich Quantum Software Stack (MQSS) through the MQV QDMI device.

	MQSS routes each circuit to a backend such as IQM at LRZ, planqc or
	Amazon Braket. The MQV QDMI device has no Qiskit adapter of its own,
	so QFw wraps the open device in MQT Core's generic QDMIBackend.
	"""
	provider = "mqv"
	requires = "MQV QDMI device package (mqss-qdmi-mqv)"
	# OpenQASM 2 first, which the LRZ devices behind MQSS take, then 3.
	PROGRAM_FORMATS = ("QASM2", "QASM3")

	def access(self, credential=None):
		# The reservation's token first, then QFW_API_KEY, then the user's
		# credential DB entry, as for the IQM QDMI device. The endpoint
		# can also come from the device URL or its catalogue entry.
		# The MQV QDMI device has no default catalogue entry in QFw.
		login = resolve_login(
			self._descriptor, credential, self.provider,
			lambda login: not login["token"],
			"Could not resolve access to the MQV QDMI device. Set "
			"QFW_API_KEY or configure device access")
		device_id = self._descriptor.get("qdmi_device_id")
		missing = []
		if not device_id:
			missing.append("its QDMI device id (qdmi-device-id in device-access config)")
		if not login["token"]:
			missing.append("a token (QFW_API_KEY or device-access api_key)")
		if missing:
			raise DEFwExecutionError(
				"A session with the MQV QDMI device needs " + " and ".join(missing))
		base_url = login["base_url"] or self._descriptor.get("url")
		return {
			"qdmi_device_id": str(device_id),
			"base_url": base_url.rstrip("/") if base_url else None,
			"token": login["token"],
		}

	def open_backend(self, access):
		from mqt.core.qdmi import builtin_driver
		device_id = access["qdmi_device_id"]
		if device_id not in builtin_driver.registered_device_ids():
			raise DEFwExecutionError(
				f"no QDMI device {device_id!r} is registered; install "
				f"{self.requires} to register its catalogue entries")
		from mqt.core.plugins.qiskit import QDMIBackend
		settings = {key: value for key, value in access.items()
			if key != "qdmi_device_id" and value not in (None, "")}
		device = builtin_driver.open_device(device_id, **settings)
		return QDMIBackend(device=device)

	def describe(self, access):
		return access.get("qdmi_device_id")

	def encode(self, driver, source, info, backend):
		# The circuit is compiled to the device's own target, which MQSS
		# reports, then serialized in the first format the device takes.
		device = backend.device
		supported = {fmt.name for fmt in device.supported_program_formats()}
		name = next((fmt for fmt in self.PROGRAM_FORMATS if fmt in supported), None)
		if name is None:
			raise DEFwExecutionError(
				f"MQV QDMI device {device.name()!r} takes none of "
				f"{', '.join(self.PROGRAM_FORMATS)}; it reports "
				f"{sorted(supported) or 'no program formats'}")
		from mqt.core.qdmi import ProgramFormat
		from util.iqm_transcode import load_qiskit_circuit
		circuit = load_qiskit_circuit(source)
		if circuit.parameters:
			raise DEFwExecutionError("The MQV QDMI device requires bound parameters")
		return _encode_qasm(circuit, backend, getattr(ProgramFormat, name))

	def check_shots(self, shots):
		if shots <= 0:
			raise DEFwExecutionError("The MQV QDMI device requires a positive shot count")
		return super().check_shots(shots)


PROFILES = {
	IqmQdmiProfile.provider: IqmQdmiProfile,
	BraketQdmiProfile.provider: BraketQdmiProfile,
	IbmQdmiProfile.provider: IbmQdmiProfile,
	PasqalQdmiProfile.provider: PasqalQdmiProfile,
	MqvQdmiProfile.provider: MqvQdmiProfile,
}


def profile_for(descriptor):
	"""The profile for a resource descriptor's provider (default iqm)."""
	provider = str(
		(descriptor or {}).get("provider") or DEFAULT_PROVIDER).lower()
	profile = PROFILES.get(provider)
	if profile is None:
		raise DEFwExecutionError(
			f"the QDMI driver has no profile for provider {provider!r}; it "
			f"knows {sorted(PROFILES)}")
	return profile(descriptor)
