# Shared circuit -> IQM circuit transcode.
#
# Extracted from svc_iqm_qpm/util_iqm.py so both the native IQM service and the
# QRMI/QDMI shim (svc_lib_qpm) build IQM circuits the same way.
# build_iqm_circuit(circuit, dynamic_architecture, mapping) is the entry point.
# A circuit that is already native is serialized as it is. One that is not
# gets transpiled, with a client if the caller has one and from the dynamic
# architecture alone otherwise.
# circuit is OpenQASM 2 text, or a QuantumCircuit that arrived as QPY (see
# util.circuit_payload). It serializes via iqm.qiskit_iqm when possible and
# falls back to a manual translation of native OpenQASM gates.
# dynamic_architecture is the IQM dynamic quantum architecture (a dict or an
# iqm-client object; to_jsonable coerces it).

from defw_exception import DEFwExecutionError
from dataclasses import asdict, is_dataclass
from uuid import UUID
import logging
import math
import re


def to_jsonable(value):
	if value is None or isinstance(value, (str, int, float, bool)):
		return value
	if isinstance(value, UUID):
		return str(value)
	if isinstance(value, dict):
		return {str(k): to_jsonable(v) for k, v in value.items()}
	if isinstance(value, (list, tuple, set, frozenset)):
		return [to_jsonable(v) for v in value]
	if is_dataclass(value):
		return to_jsonable(asdict(value))
	if hasattr(value, "model_dump"):
		return to_jsonable(value.model_dump(mode="json"))
	if hasattr(value, "dict"):
		return to_jsonable(value.dict())
	return str(value)


def load_iqm_pulse_module():
	try:
		from iqm.pulse import Circuit, CircuitOperation
	except Exception as exc:
		raise DEFwExecutionError(
			f"failed to import iqm.pulse circuit objects: {exc}") from exc
	return Circuit, CircuitOperation


def active_qubits(dynamic_architecture):
	data = to_jsonable(dynamic_architecture)
	qubits = data.get("qubits") or []
	if not qubits:
		raise DEFwExecutionError(
			"IQM dynamic architecture did not report active qubits")
	return [str(qubit) for qubit in qubits]


def logical_to_physical_qubits(qasm_circuit, dynamic_architecture, mapping):
	physical = active_qubits(dynamic_architecture)
	num_qubits = getattr(qasm_circuit, "num_qubits", 0)
	if mapping:
		if isinstance(mapping, dict):
			return {
				index: str(mapping.get(index, mapping.get(str(index))))
				for index in range(num_qubits)
			}
		return {index: str(value) for index, value in enumerate(mapping)}

	if num_qubits > len(physical):
		raise DEFwExecutionError(
			f"circuit requires {num_qubits} qubits but IQM reports "
			f"{len(physical)} active qubits")
	return {index: physical[index] for index in range(num_qubits)}


def eval_angle(value):
	allowed = {"pi": math.pi}
	try:
		return float(eval(value, {"__builtins__": {}}, allowed))
	except Exception as exc:
		raise DEFwExecutionError(
			f"unsupported angle expression in OpenQASM: {value!r}") from exc


def split_qasm_statements(qasm):
	statements = []
	for line in qasm.splitlines():
		line = line.split("//", 1)[0].strip()
		if not line:
			continue
		for part in line.split(";"):
			part = part.strip()
			if part:
				statements.append(part)
	return statements


# The entry of a circuit's metadata that says which classical bits its
# measurements write. Every build function below sets it.
CLASSICAL_BITS = "classical_bits"


def classical_bits(instructions, bits_by_key, width):
	"""Describe where the measurements of an IQM circuit put their results.

	Returns {"width": the number of classical bits in the circuit, "keys":
	[[measurement key, [classical bit of each measured qubit]], ...]}, in the
	order of the measurements.
	"""
	return {
		"width": width,
		"keys": [
			[operation.args["key"], list(bits_by_key[operation.args["key"]])]
			for operation in instructions if operation.name == "measure"],
	}


def qiskit_classical_bits(instructions, serialized, original):
	# The serializer names each measurement after its register and bit. Ask
	# its own class for the name of every bit rather than take names apart.
	# The bits are those of the original circuit, because the transpiler
	# drops a classical register that nothing measures into.
	from iqm.qiskit_iqm.qiskit_to_iqm import MeasurementKey
	original_bit = {
		(register.name, index): original.find_bit(clbit).index
		for register in original.cregs
		for index, clbit in enumerate(register)}
	bits_by_key = {}
	for clbit in serialized.clbits:
		registers = serialized.find_bit(clbit).registers
		if registers:
			register, index = registers[0]
			key = str(MeasurementKey.from_clbit(clbit, serialized))
			bits_by_key[key] = [original_bit[register.name, index]]
	return classical_bits(instructions, bits_by_key, original.num_clbits)


def key_counts_by_classical_bit(counts, keys, layout):
	"""Key a histogram by classical bit, with bit 0 rightmost, as Qiskit does.

	counts has the bits in the order of keys, the first one leftmost. layout
	is what classical_bits returned for the circuit. A classical bit that no
	measurement writes reads 0. Keys that are not exactly those of the
	circuit are an error, because a guess would give wrong counts that look
	right.
	"""
	bits_by_key = {key: bits for key, bits in layout["keys"]}
	if sorted(keys) != sorted(bits_by_key):
		raise DEFwExecutionError(
			f"IQM returned counts for the measurements {sorted(keys)}, but "
			f"the circuit has {sorted(bits_by_key)}")
	order = [bit for key in keys for bit in bits_by_key[key]]
	width = layout["width"]
	keyed = {}
	for outcome, count in counts.items():
		if len(outcome) != len(order):
			raise DEFwExecutionError(
				f"IQM returned the outcome {outcome!r} for a circuit that "
				f"measures {len(order)} bits")
		out = ["0"] * width
		for value, bit in zip(outcome, order):
			out[width - 1 - bit] = value
		key = "".join(out)
		keyed[key] = keyed.get(key, 0) + int(count)
	return keyed


def counts_by_classical_bit(measurement_counts, iqm_circuit):
	"""Return the counts of one circuit from IQM's measurement_counts.

	IQM joins the bits of an outcome in the order of the measurement_keys it
	sends along, the first one leftmost. The device orders them as the
	circuit measures. So a circuit that measures its bits in order reads
	backwards against Qiskit, and any other one reads in no order a client
	could expect.
	"""
	data = to_jsonable(measurement_counts)
	if not data:
		return {}
	if isinstance(data, dict):
		data = [data]
	if len(data) != 1:
		raise DEFwExecutionError(
			f"IQM returned counts for {len(data)} circuits instead of one")
	keys = data[0].get("measurement_keys")
	if keys is None:
		raise DEFwExecutionError(
			"IQM returned counts without measurement_keys, so their bits "
			"cannot be told apart")
	return key_counts_by_classical_bit(
		data[0].get("counts") or {}, keys,
		iqm_circuit.metadata[CLASSICAL_BITS])


def load_qiskit_circuit(circuit):
	# A QuantumCircuit, loaded from QPY by util.circuit_payload, is used as it
	# is. OpenQASM 2 text is parsed.
	if not isinstance(circuit, str):
		return circuit
	qasm = circuit
	try:
		from qiskit import QuantumCircuit
		try:
			from qiskit import qasm2
			return qasm2.loads(qasm)
		except Exception:
			return QuantumCircuit.from_qasm_str(qasm)
	except Exception as exc:
		raise DEFwExecutionError(
			f"failed to parse OpenQASM through qiskit: {exc}") from exc


def _iqm_backend_calibration_set_id(backend):
	calibration_set_id = getattr(backend, "_calibration_set_id", None)
	return str(calibration_set_id) if calibration_set_id is not None else None


def _architecture_calibration_set_id(backend):
	# A backend built from the architecture has no client to ask, but the
	# architecture itself names the calibration set it describes.
	architecture = getattr(backend, "architecture", None)
	calibration_set_id = getattr(architecture, "calibration_set_id", None)
	return str(calibration_set_id) if calibration_set_id is not None else None


def architecture_backend(dynamic_architecture):
	# An IQM backend built from the device's architecture alone, with no
	# connection to it.
	#
	# Transpiling needs the device's qubits and gate loci, not a session.
	# IQMBackendBase takes the architecture, and IQMBackend is only the
	# subclass that adds a client. So a path that has the architecture but no
	# client can still transpile, which is what the QRMI driver needs: QRMI
	# owns the connection and hands QFw the architecture through target().
	try:
		from iqm.iqm_client import DynamicQuantumArchitecture
		from iqm.qiskit_iqm.iqm_backend import IQMBackendBase
		from qiskit.providers import Options
	except Exception as exc:
		raise DEFwExecutionError(
			"iqm.qiskit_iqm and iqm.iqm_client are required to transpile "
			f"qiskit circuits for IQM execution: {exc}") from exc

	try:
		architecture = DynamicQuantumArchitecture.model_validate(
			to_jsonable(dynamic_architecture))
	except Exception as exc:
		# A caller that only knows the qubit list (the QDMI profile, when
		# it cannot rebuild the architecture from QDMI) cannot transpile,
		# and the caller falls back to serializing a circuit that is already
		# native.
		raise DEFwExecutionError(
			"IQM transpilation needs the device's full dynamic quantum "
			"architecture, including its gate loci, and this one does not "
			f"parse as one: {exc}") from exc

	class _TranspileOnlyBackend(IQMBackendBase):
		# run() and _default_options are abstract on IQMBackendBase but are
		# never reached. This backend exists to carry the architecture
		# through the transpiler; submitting is QRMI's job.
		@classmethod
		def _default_options(cls):
			return Options()

		@property
		def max_circuits(self):
			return None

		def run(self, run_input, **options):
			raise DEFwExecutionError(
				"this IQM backend transpiles only, it cannot submit")

	try:
		return _TranspileOnlyBackend(architecture)
	except Exception as exc:
		# IQMBackendBase reads the architecture as it builds its target, and
		# raises whatever that hits: a KeyError for an architecture with no
		# measure gate, for one. build_iqm_circuit falls back only on a
		# DEFwExecutionError, so anything else would end the run instead.
		raise DEFwExecutionError(
			"IQM could not build a transpile target from this "
			f"architecture: {exc!r}") from exc


def transpile_qiskit_to_iqm(circuit, client=None, calibration_set_id=None,
		mapping=None, dynamic_architecture=None):
	# Transpile to IQM native operations and serialize. The backend comes
	# either from a client (the native IQM QPM, which holds one) or from the
	# architecture alone (the QRMI driver, which does not).
	Circuit, _ = load_iqm_pulse_module()
	try:
		from iqm.qiskit_iqm import transpile_to_IQM
		from iqm.qiskit_iqm.qiskit_to_iqm import serialize_instructions
	except Exception as exc:
		raise DEFwExecutionError(
			"iqm.qiskit_iqm is required to transpile qiskit circuits "
			f"for IQM execution: {exc}") from exc

	if client is not None:
		try:
			from iqm.qiskit_iqm import IQMBackend
		except Exception as exc:
			raise DEFwExecutionError(
				"iqm.qiskit_iqm is required to transpile qiskit circuits "
				f"for IQM execution: {exc}") from exc
		try:
			backend = IQMBackend(
				client, calibration_set_id=calibration_set_id)
		except Exception as exc:
			# Building the backend asks the client for the architecture. A
			# failure there is one build_iqm_circuit falls back on, as for
			# any other step of transpiling.
			raise DEFwExecutionError(
				"IQM could not build a backend from the client: "
				f"{exc!r}") from exc
	else:
		backend = architecture_backend(dynamic_architecture)

	qiskit_circuit = load_qiskit_circuit(circuit)
	try:
		index_to_name = None
		restrict_to_qubits = None
		initial_layout = None
		if mapping:
			index_to_name = logical_to_physical_qubits(
				qiskit_circuit, backend.architecture, mapping)
			resonators = backend.architecture.computational_resonators
			# A star device couples its qubits only through its resonators.
			index_to_name.update({
				len(index_to_name) + offset: resonator
				for offset, resonator in enumerate(resonators)})
			restrict_to_qubits = list(index_to_name.values())
			# Pinned only for a star: a crystal device lets the transpiler
			# pick the order within the mapped qubits, which can save a SWAP.
			if resonators:
				initial_layout = list(range(qiskit_circuit.num_qubits))
		transpiled = transpile_to_IQM(
			qiskit_circuit,
			backend,
			initial_layout=initial_layout,
			restrict_to_qubits=restrict_to_qubits,
		)
		# Naming the qubits is the part that goes wrong quietly. A restricted
		# transpile renumbers the circuit onto the restricted set, so index 0
		# is the first RESTRICTED qubit, not the device's first. iqm documents
		# this on transpile_to_IQM: pass the matching qubit_index_to_name.
		# logical_to_physical_qubits already built that map, so use it, and
		# only fall back to the device's full index map when nothing was
		# restricted.
		if index_to_name is None:
			index_to_name = {
				index: backend.index_to_qubit_name(index)
				for index in range(transpiled.num_qubits)
			}
		instructions = tuple(serialize_instructions(
			transpiled, qubit_index_to_name=index_to_name))
		layout = qiskit_classical_bits(
			instructions, transpiled, qiskit_circuit)
	except Exception as exc:
		raise DEFwExecutionError(
			"IQM could not transpile the circuit to native operations. "
			f"Error: {exc}") from exc

	metadata = dict(getattr(transpiled, "metadata", None) or {})
	metadata["qfw_transpiled_to_iqm"] = True
	metadata["logical_to_physical"] = index_to_name
	metadata[CLASSICAL_BITS] = layout
	effective_calibration_set_id = (
		_iqm_backend_calibration_set_id(backend)
		or _architecture_calibration_set_id(backend))
	if effective_calibration_set_id is not None:
		metadata["iqm_calibration_set_id"] = effective_calibration_set_id
	return Circuit(
		name=transpiled.name or qiskit_circuit.name or "qfw_iqm_circuit",
		instructions=instructions,
		metadata=to_jsonable(metadata),
	)


def serialize_qiskit_to_iqm(circuit, dynamic_architecture, mapping):
	Circuit, _ = load_iqm_pulse_module()
	try:
		from iqm.qiskit_iqm import qiskit_to_iqm
	except Exception as exc:
		raise DEFwExecutionError(
			"iqm.qiskit_iqm is required to serialize qiskit circuits "
			f"for IQM execution: {exc}") from exc

	qiskit_circuit = load_qiskit_circuit(circuit)
	index_to_name = logical_to_physical_qubits(
		qiskit_circuit, dynamic_architecture, mapping)
	try:
		instructions = qiskit_to_iqm.serialize_instructions(
			qiskit_circuit, index_to_name)
		layout = qiskit_classical_bits(
			instructions, qiskit_circuit, qiskit_circuit)
	except Exception as exc:
		raise DEFwExecutionError(
			"IQM could not serialize the circuit. Transpile the circuit "
			f"to IQM-supported native operations first. Error: {exc}") from exc

	return Circuit(
		name=qiskit_circuit.name or "qfw_iqm_circuit",
		instructions=tuple(instructions),
		metadata={
			"logical_to_physical": index_to_name,
			CLASSICAL_BITS: layout,
		},
	)


def parse_ref(ref, regs, kind="qubit"):
	ref = ref.strip()
	match = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\[(\d+)\]$", ref)
	if match:
		reg, index = match.group(1), int(match.group(2))
		if reg not in regs or index >= regs[reg]:
			raise DEFwExecutionError(f"unknown OpenQASM {kind} reference {ref}")
		return [(reg, index)]
	if ref in regs:
		return [(ref, index) for index in range(regs[ref])]
	raise DEFwExecutionError(f"unknown OpenQASM {kind} reference {ref}")


def build_manual_iqm_circuit(qasm, dynamic_architecture, mapping):
	Circuit, CircuitOperation = load_iqm_pulse_module()
	statements = split_qasm_statements(qasm)
	qregs = {}
	cregs = {}
	operations = []
	bits_by_key = {}

	for statement in statements:
		if statement.startswith("OPENQASM") or statement.startswith("include"):
			continue
		match = re.match(r"^qreg\s+(\w+)\[(\d+)\]$", statement)
		if match:
			qregs[match.group(1)] = int(match.group(2))
			continue
		match = re.match(r"^creg\s+(\w+)\[(\d+)\]$", statement)
		if match:
			cregs[match.group(1)] = int(match.group(2))
			continue

	if not qregs:
		raise DEFwExecutionError("OpenQASM input does not define a qreg")

	total_qubits = sum(qregs.values())
	physical = active_qubits(dynamic_architecture)
	if total_qubits > len(physical):
		raise DEFwExecutionError(
			f"circuit requires {total_qubits} qubits but IQM reports "
			f"{len(physical)} active qubits")

	ordered = []
	for reg, size in qregs.items():
		for index in range(size):
			ordered.append((reg, index))
	if mapping:
		if isinstance(mapping, dict):
			qubit_map = {
				key: str(mapping.get(f"{key[0]}[{key[1]}]",
							 mapping.get(key[1], mapping.get(str(key[1])))))
				for key in ordered
			}
		else:
			qubit_map = {key: str(mapping[index])
				     for index, key in enumerate(ordered)}
	else:
		qubit_map = {key: physical[index] for index, key in enumerate(ordered)}

	# The place of each register's bit 0 among all classical bits.
	first_bit = {}
	num_clbits = 0
	for reg, size in cregs.items():
		first_bit[reg] = num_clbits
		num_clbits += size

	for statement in statements:
		if statement.startswith(("OPENQASM", "include", "qreg", "creg")):
			continue
		if statement.startswith("barrier"):
			refs = statement[len("barrier"):].strip()
			locus = []
			for ref in refs.split(","):
				locus.extend(qubit_map[key] for key in parse_ref(ref, qregs))
			operations.append(CircuitOperation(
				name="barrier", locus=tuple(locus), args={}))
			continue
		if statement.startswith("measure"):
			match = re.match(r"^measure\s+(.+)\s+->\s+(.+)$", statement)
			if not match:
				raise DEFwExecutionError(
					f"unsupported OpenQASM measurement: {statement}")
			qrefs = parse_ref(match.group(1), qregs)
			cref = match.group(2).strip()
			key = "m"
			match_cref = re.match(r"^(\w+)\[(\d+)\]$", cref)
			if match_cref:
				key = f"{match_cref.group(1)}{match_cref.group(2)}"
			crefs = [
				first_bit[reg] + index
				for reg, index in parse_ref(cref, cregs, "classical")]
			if len(crefs) != len(qrefs):
				raise DEFwExecutionError(
					f"OpenQASM measurement of {len(qrefs)} qubits into "
					f"{len(crefs)} classical bits: {statement}")
			bits_by_key[key] = crefs
			operations.append(CircuitOperation(
				name="measure",
				locus=tuple(qubit_map[key] for key in qrefs),
				args={"key": key},
			))
			continue
		match = re.match(r"^(\w+)(?:\(([^)]*)\))?\s+(.+)$", statement)
		if not match:
			raise DEFwExecutionError(
				f"unsupported OpenQASM statement: {statement}")
		gate, params, refs = match.group(1), match.group(2), match.group(3)
		refs = [ref.strip() for ref in refs.split(",")]
		locus = tuple(qubit_map[key] for ref in refs for key in parse_ref(ref, qregs))
		if gate == "x":
			operations.append(CircuitOperation(
				name="prx", locus=locus, args={"angle": math.pi,
							       "phase": 0.0}))
		elif gate == "rx" and params is not None:
			operations.append(CircuitOperation(
				name="prx", locus=locus, args={"angle": eval_angle(params),
							       "phase": 0.0}))
		elif gate == "ry" and params is not None:
			operations.append(CircuitOperation(
				name="prx", locus=locus, args={"angle": eval_angle(params),
							       "phase": math.pi / 2}))
		elif gate == "cz":
			operations.append(CircuitOperation(
				name="cz", locus=locus, args={}))
		else:
			raise DEFwExecutionError(
				"IQM service can only manually translate native "
				f"OpenQASM gates x, rx, ry, cz, barrier, measure. "
				f"Unsupported statement: {statement}")

	return Circuit(
		name="qfw_iqm_circuit",
		instructions=tuple(operations),
		metadata={
			"logical_to_physical": to_jsonable(qubit_map),
			CLASSICAL_BITS: classical_bits(
				operations, bits_by_key, num_clbits),
		},
	)


def openqasm2_for_manual_translation(circuit):
	# The manual translation reads OpenQASM 2 text. A circuit that arrived as
	# QPY is exported for it, which fails for anything OpenQASM 2 cannot hold.
	if isinstance(circuit, str):
		return circuit
	try:
		from qiskit import qasm2
		return qasm2.dumps(circuit)
	except Exception as exc:
		raise DEFwExecutionError(
			"IQM could not serialize the circuit, and it cannot be written as "
			f"OpenQASM 2 for the manual translation either: {exc}") from exc


def build_iqm_circuit(circuit, dynamic_architecture, mapping,
		      client=None, calibration_set_id=None):
	# Four tiers. A caller with a client transpiles first, as it always has.
	# Otherwise a circuit that is already native is serialized as it is, and
	# only a circuit that cannot be serialized is transpiled.
	#
	# Serializing before transpiling is deliberate. The serializer takes the
	# circuit verbatim, so a caller that laid its own circuit out on chosen
	# qubits keeps that layout, while the transpiler is free to re-route and
	# re-lay-out. Trying it first means every input that works today takes
	# the path it takes today, and the transpile tier below only catches what
	# currently has nowhere to go.
	#
	# That tier is the one that matters for QRMI. Transpiling needs the
	# device's qubits and gate loci, not a session, so a caller holding the
	# architecture and no client can still do it (see architecture_backend).
	# Without it a plain h or cx fails the whole chain, because the
	# serializer accepts native operations only and the manual translator
	# below knows just x, rx, ry, cz, barrier and measure.
	if client is not None:
		try:
			return transpile_qiskit_to_iqm(
				circuit,
				client,
				calibration_set_id=calibration_set_id,
				mapping=mapping,
			)
		except DEFwExecutionError as exc:
			logging.debug(
				f"falling back to direct IQM QASM serialization: {exc}")
	try:
		return serialize_qiskit_to_iqm(circuit, dynamic_architecture, mapping)
	except DEFwExecutionError as exc:
		logging.debug(f"falling back to IQM transpilation: {exc}")
	if client is None:
		try:
			return transpile_qiskit_to_iqm(
				circuit,
				None,
				calibration_set_id=calibration_set_id,
				mapping=mapping,
				dynamic_architecture=dynamic_architecture,
			)
		except DEFwExecutionError as exc:
			logging.debug(
				f"falling back to manual IQM QASM translation: {exc}")
	return build_manual_iqm_circuit(
		openqasm2_for_manual_translation(circuit),
		dynamic_architecture, mapping)
