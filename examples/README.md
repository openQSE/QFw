# QFw Examples

These scripts are intended to run after the QFw environment has been
activated inside a Slurm allocation. They are integration examples, not
unit tests. Run `man 7 qfw-examples` for the installed overview and
`man 1 <script-name>` for a public wrapper's complete command reference.

```bash
source /opt/openqse/qfw/current/bin/qfw-activate
cd "$QFW_SHARE_DIR/examples"
```

Each compatible wrapper accepts `--service-mode local|site` and `--backend`.
Local mode selects the installed `local` profile and starts only the requested
application-owned backend. Site mode uses the installed default site-only
runtime and resolves an existing site-owned QPM. Neither mode requires an
application-generated runtime file. Both modes run through `qfw-srun` and call
`qfw-teardown` even when the application fails. Do not call `qfw-deactivate`
until the wrapper has completed.

A wrapper that is stopped with `SIGTERM` or `SIGHUP` releases its reservation
and tears down before it exits, with status 143 or 129. Send the signal to the
wrapper's process group, as `timeout` does. A signal sent to the wrapper
process alone takes effect only when the step it is running ends.

Example scripts are quiet by default. Pass `--verbose` before the wrapper's
positional arguments to enable shell command tracing:

```bash
./qfw_ghz.sh --verbose qiskit 4 nwqsim 1
```

Each wrapper and example emits a result record. Standard output shows a
human-readable, pretty-printed JSON block whose opening line starts with
`QFW_EXAMPLE_RESULT `. When `QFW_EXAMPLE_RESULT_FILE` is set, the same record
is appended to that file as compact, one-record-per-line JSONL for machine
consumption. The stable fields are:

```text
QFW_EXAMPLE_RESULT {
  "artifacts": {},
  "details": {},
  "example": "ghz-qiskit",
  ...
}
```

Other structured records emitted by the example drivers use the same
pretty-printed stdout format, including `QFW_SLURM_DRIVER_RESULT`,
`QFW_EXAMPLE_RESERVATION`, `QFW_FAKE_IQM_STRESS_RESULT`, and chemistry and IQM
result prefixes. Files whose names end in `.jsonl` remain compact JSONL and
should be used by automation instead of parsing terminal output.

```text
schema: qfw-example-wrapper-v1 or qfw-example-result-v1
kind: wrapper or example
example: example name
status: ok, error, or running
timestamp_ns: record timestamp
parameters: example input parameters
metrics: example-specific measurements
artifacts: generated files, when any
```

## Quick Run

```bash
./qfw_init_test.sh
./qfw_mpi_smoke.sh
./qfw_shim_smoke.sh --lib qrmi
./qfw_qiskit_simple.sh 4
./qfw_ghz.sh qiskit 4 nwqsim 1
./qfw_pennylane.sh
./qfw_qaoa.sh nwqsim
./qfw_qiskit_vqe.sh 1
./qfw_supermarq.sh sync 1 4 128 false ghz nwqsim
./qfw_job_stream.sh --jobs 10 --interval 0.5
```

Run the compatible examples locally against NWQSim:

```bash
./qfw_run_all.sh --service-mode local --backend nwqsim
```

Run them against an existing site-owned QPM:

```bash
./qfw_run_all.sh \
  --service-mode site \
  --backend nwqsim
```

The site configuration comes from the activated `QFW_SITE_CONFIG`. Pass
`--site-config` only to override it for that invocation. `--runtime-config` is
also an advanced override, not a requirement for site mode.

The runner continues after failures, prints a final summary, and exits
nonzero if any example fails. Logs, per-example JSONL files, and
`summary.jsonl` are written under
`$QFW_RUN_BASE_DIR/examples-run-<timestamp>`. If `QFW_RUN_BASE_DIR` is unset,
`qfw_run_all.sh` uses `${TMPDIR:-/tmp}/examples-run-<timestamp>`.

Useful overrides:

```bash
./qfw_run_all.sh --tests init-test,qiskit-simple,ghz-qiskit
QFW_RUN_ALL_QUBITS=4 QFW_RUN_ALL_VQE_ITERS=1 ./qfw_run_all.sh
QFW_RUN_ALL_SHIM_LIB=qrmi ./qfw_run_all.sh
```

The aggregate runner intentionally excludes `qfw_mpi_smoke.sh`; MPI validation
has its own placement and task-count contract and remains a separate command.
The shim smoke test runs only in local mode because it owns a specialized
service. VQE is skipped for backends without the required statevector result.
The `ibm-simple` case runs only with `QFW_RUN_ALL_IBM=1`, since it needs access
to an IBM device. With `--service-mode local` it also needs
`QFW_IBM_LOCAL_DEVICE_CONFIG`; without it the case is skipped.
Every selected case must emit a successful terminal wrapper record to pass.

The fake IQM stress fixture is also run separately because it exercises a
bounded admission/scheduler matrix rather than a single application smoke.

## Example Wrappers

### `qfw_init_test.sh`

Validates that QFw can start and construct the configured Qiskit
backends.

```bash
./qfw_init_test.sh
```

### `qfw_mpi_smoke.sh`

Starts only the MPI smoke service from `qfw_mpi_smoke_services.yaml`,
runs the MPI-backed smoke API, and verifies rank/pid output.

```bash
./qfw_mpi_smoke.sh
```

Optional environment overrides:

```bash
QFW_MPI_SMOKE_NP=2 QFW_MPI_SMOKE_TIMEOUT=40 ./qfw_mpi_smoke.sh
```

### `qfw_shim_smoke.sh`

Starts only the QRMI/QDMI bifurcation shim service from
`qfw_shim_smoke_services.yaml`, resolves the shim QPM through DEFw-dirsvc, and
calls the shim service over DEFw RPC. The test covers device introspection,
coupling graph, calibration snapshot, backend info, async circuit execution,
completion notification, and last-job metadata.

This specialized case is not part of a simulator-backed `qfw_run_all.sh`
matrix. Select it explicitly with `--service-mode local --backend shim`.

```bash
./qfw_shim_smoke.sh --lib qdmi
./qfw_shim_smoke.sh --lib qrmi
./qfw_shim_smoke.sh --lib qdmi --call get_device_info
./qfw_shim_smoke.sh --lib qrmi --call async_run
```

`--lib` selects one shim library from the client for every call. To compare
libraries, `--libs` takes an ordered preference list and runs each
introspection call through those libraries in turn (a library that does not
serve a call is skipped), so you can see QDMI and QRMI results back-to-back:

```bash
./qfw_shim_smoke.sh --libs qdmi,qrmi
./qfw_shim_smoke.sh --libs qdmi,qrmi --call get_device_info
```

A Qiskit program running on the shim QPM picks the library the same way, per
job. In code, pass `lib="qdmi"` to `QFwBackend.run()`, set
`backend.options.lib`, or put `"lib"` in the Sampler's or Estimator's
`run_options`. For a program you do not edit, set `QFW_SHIM_LIB` in the batch
script instead:

```bash
QFW_SHIM_LIB=qdmi ./qfw_qiskit_simple.sh --service-mode site --backend shim 3
```

With no choice the shim runs the circuit through the device's execution owner,
which is QRMI unless its device-access entry says otherwise. Naming a library
for a QPM that is not the shim is an error.

### `qfw_pulser.sh`

Runs one Pulser program on a Pasqal device through the shim QPM, with Pulser's
own `QPUBackend` and `qfw_pulser.QFwConnection`, and prints the results. It
starts the shim service from `qfw_pulser_services.yaml` bound to a device in
`qfw_pulser_device_access.yaml` and reserves it. The application environment
needs `setup/pulser-requirements.txt`.

The program fetches the device's Pulser specs through the QPM and places its
atoms on a calibrated layout, at least 15 um apart. A global drive of
pi rad/us runs for 500 ns, a pi/2 pulse that spreads each atom evenly over its
two states, and then for 1000 ns, a pi pulse that flips every atom. An
emulator accepts programs built for any real device it reports; `--build-on`
picks which (FRESNEL_CAN1 by default). A device can require its layout to be
filled to a minimum fraction: FRESNEL needs 42 atoms on its 120 traps, which
then interact, so run it with `--atoms 42`.

`pasqal-emu-free` is Pasqal Cloud's EMU_FREE and `pasqal-fresnel` the FRESNEL
QPU. The QPM service opens them with the token in `QFW_API_KEY`, billed to
`QFW_PASQAL_PROJECT_ID`:

```bash
QFW_API_KEY=... QFW_PASQAL_PROJECT_ID=... ./qfw_pulser.sh
QFW_API_KEY=... QFW_PASQAL_PROJECT_ID=... \
	./qfw_pulser.sh --device-id pasqal-fresnel --atoms 42
```

Install `setup/qdmi-requirements.txt` in the service environment to use the
released Pasqal QDMI device. The same example runs through QDMI, or compares
both libraries, with the same token and project:

```bash
./qfw_pulser.sh --libs qdmi
./qfw_pulser.sh --libs qrmi,qdmi
```

See the [Pasqal QDMI recipe](../docs/recipes/run-against-pasqal.md) for
native service-account authentication and site configuration.

### `measure_shim_introspection.py`

Measures what device introspection costs through each shim library, cold and
warm, for the QRMI/QDMI comparison. Read-only: no circuits, no QPU time.

Unlike the wrappers above this is a standalone script. It drives the shim
drivers directly rather than going through the QPM service, so DEFw RPC does
not sit in the measurement, and it needs no Slurm allocation — QRMI's
`target()` is not reservation-bound and QDMI needs only an initialized session.
Activate the environment and run it:

```bash
python measure_shim_introspection.py
python measure_shim_introspection.py --repeat 5 --warm-iterations 10
python measure_shim_introspection.py --json
```

The two libraries pay their network cost at different moments — QRMI on the
first call (`target()`, then cached per driver instance), QDMI at open (session
init fetches the device data) — so the report separates open, first call, and
warm calls, and compares the cold totals. Each cold sample runs in a fresh
subprocess, because both drivers cache on the instance and the QDMI device
registration and its loaded device library are process-wide.

The script refuses to report a timing whose call returned no qubits. QRMI's
`target()` does not raise when its fetches fail; it substitutes nulls, so an
unreachable endpoint otherwise yields believable numbers that measure only the
speed of failing.

### `qfw_qiskit_simple.sh`

Runs a simple Qiskit GHZ-style circuit through the selected QFw backend. The
argument is the number of qubits.

```bash
./qfw_qiskit_simple.sh 4
```

### `qfw_qiskit_simple_w_mqt.sh`

Runs the same circuit as `qfw_qiskit_simple.sh`, but first compiles it with the
MQT compiler.

The argument passed to the script is the number of qubits for the GHZ-style
circuit.

```bash
./qfw_qiskit_simple_w_mqt.sh 4
```

A program can also leave the choice to its batch script. A
`QFwBackend.compile()` call that names no compiler uses `QFW_COMPILER`, which
is `qiskit` or `mqt`. With the variable unset, Qiskit compiles. So a program
that calls

```python
qc = backend.compile(qc)
```

compiles with MQT Core when its batch script sets

```bash
export QFW_COMPILER=mqt
```

A compiler named in the call wins over the variable, so
`qfw_qiskit_simple_w_mqt.sh` always uses MQT. `qfw_qiskit_simple.sh` never
calls `compile()`, so the variable does not change it. Any other value is an
error.

### `qfw_ghz.sh`

Runs the GHZ example through either the Qiskit or PennyLane frontend.

Arguments:

```text
framework: qiskit or pennylane
num-qubits: number of qubits
backend: QFw provider backend name
iterations: number of repeated runs
```

Example:

```bash
./qfw_ghz.sh qiskit 4 nwqsim 4
```

### `qfw_pennylane.sh`

Runs the fixed PennyLane remote-backend example against the selected QFw
backend.

```bash
./qfw_pennylane.sh
```

### `qfw_qaoa.sh`

Runs the Qiskit QAOA Max-Cut example. The argument selects the simulator
backend.

```bash
./qfw_qaoa.sh nwqsim
./qfw_qaoa.sh tnqvm
```

### `qfw_qiskit_vqe.sh`

Runs the Qiskit VQE example against the NWQ-Sim statevector backend. The
argument is the maximum number of optimizer iterations.

```bash
./qfw_qiskit_vqe.sh 1
```

### `qfw_supermarq.sh`

Runs the SupermarQ example through QFw.

Arguments:

```text
run: sync or async
iterations: number of iterations
startqbit: starting qubit count
shots: number of shots
increase: true or false
method: ghz or vqe
backend: tnqvm, nwqsim, or qb
```

Example:

```bash
./qfw_supermarq.sh sync 1 4 128 false ghz nwqsim
```

### `qfw_job_stream.sh`

Streams Qiskit jobs through one QFw backend: a mix of GHZ and random circuits
over a range of qubit counts, at an interval, from one or more concurrent
workers, for a number of jobs or a length of time. It is the load generator
for the telemetry dashboards (`docs/design/benchmarking.md`), and a plain way
to keep a QPM busy.

```bash
./qfw_job_stream.sh --jobs 20                              # twenty jobs, one a second
./qfw_job_stream.sh --jobs 0 --duration 600 --interval 2   # ten minutes
./qfw_job_stream.sh --workers 3 --jobs 30 --qubits 3-8     # three concurrent submitters
./qfw_job_stream.sh --service-mode site --backend fake-iqm --jobs 50 --tolerate-failures
```

Each worker owns a `QFwBackend`, so `--workers` above one means concurrent
jobs at the QPM, which is what makes the queue and dispatch hops visible on
the dashboard. The reservation the wrapper makes is sized from the options:
its task count is the number of jobs and its walltime covers the run with a
margin. One line per job is printed with the `QFW_JOB_STREAM ` prefix, and
the terminal `qfw-example-result-v1` record carries the counts, latency
p50/p95/mean/max, jobs per minute, and every job's outcome. A failed job
does not end the stream unless `--stop-on-error` is given; the exit status
is nonzero if any job failed unless `--tolerate-failures` is given. `--seed`
makes the plan and the random circuits reproducible.

With the telemetry stack up (`QFW_TELEMETRY=otlp` in the environment), every
job shows on the QFw Jobs dashboard as it runs.

### `qfw_fake_iqm_stress.sh`

Starts a deterministic fake `fake-iqm-20q` QPM and runs the
qhw-admission/qhw-scheduler stress driver. The wrapper uses only
`qfw-setup`, `qfw-srun`, and `qfw-teardown`.

```bash
./qfw_fake_iqm_stress.sh --scenario-set startup
./qfw_fake_iqm_stress.sh --scenario-set smoke --workers 2 --tasks-per-worker 2
./qfw_fake_iqm_stress.sh --scenario-set admission
./qfw_fake_iqm_stress.sh --scenario-set scheduler --workers 2 --tasks-per-worker 2
./qfw_fake_iqm_stress.sh --scenario-set hybrid --waves 2 --harness-walltime 120
```

Scenario records are printed with `QFW_FAKE_IQM_STRESS_RESULT ` and include
policy configuration, reservation decisions, capacity and scheduler snapshots,
worker submissions, completion records, timing metadata, release results, and
final leak checks.

### `qfw_chem_app.sh`

Runs a chemistry application script by name from
`examples/tests/chemistry_example_aim2`. Use this only when that
application tree is present.

```bash
./qfw_chem_app.sh <script-name.py>
```

Use the common execution options to select a site-owned hardware QPM:

```bash
./qfw_chem_app.sh \
  --service-mode site \
  --backend iqm \
  <script-name.py>
```

### `qfw_iqm_chem_driver.sh`

The driver's explicit `--preflight-only` mode checks an operator-readable
credential configuration. Normal application runs leave credential and
entitlement validation to the QPM. The driver reserves through the Slurm-style
driver, runs the chemistry application against an existing IQM QPM, and
records evidence. Pass the canonical site file directly with `--site-config`.
The command does not source state from a service manager run directory.

Long-running site-service startup, application validation, and interruption
recovery are documented in `docs/recipes`.

### `qfw_ibm_simple.sh`

Runs a simple parameterized 3-qubit qiskit circuit against an IBM device.

The circuit's `param_values` run option is a mapping of parameter name to value.
Qiskit `Parameter` keys are accepted and converted to their names before the
job is sent to the QPM.

Variables override:

```text
QFW_IBM_SHOTS: number of shots per circuit. Default is 64.
QFW_IBM_LOCAL_DEVICE_CONFIG: path to device access manifest.
QFW_IBM_DEVICE: IBM device to run the circuit. Default is "ibm-fake-lagos"
```

Example of how to run it against a site QPM (inside slurm allocation).

```bash
./qfw_ibm_simple.sh --service-mode site
```

Example of how to run it against a local QPM. Inside a slurm allocation, the
reservations the allocation holds (`QFW_RESERVATIONS`) are dropped so the job
reserves through the local QPM. The device manifest is assumed to be in
`~/device-access.yaml`:

```bash
QFW_IBM_LOCAL_DEVICE_CONFIG=~/device-access.yaml ./qfw_ibm_simple.sh
```

### `qfw_qrmi_ibm.sh`

Local smoke test for IBM devices. No QPM is involved, the QFw Frontend is called
directly to test the `qrmi_driver` capabilities against an IBM device.

Variables override:

```text
QFW_IBM_LOCAL_DEVICE_CONFIG: path to device access manifest.
QFW_IBM_DEVICE: IBM device to test. Default is "ibm-fake-lagos"
```

Example running it outside a slurm allocation.

```bash
QFW_IBM_LOCAL_DEVICE_CONFIG=~/device-access.yaml ./qfw_qrmi_ibm.sh
```

## IQM Garnet Mock

`--backend iqm-garnet-mock` can be used to run examples in local mode against IQM
Resonance's noiseless 20-qubit Garnet mock API. The templates
`qfw_garnet_mock_device_access.yaml` and `qfw_garnet_mock_creds.json.example`
in this directory are used for that. For setup steps, see
[Run QFw Against the IQM Garnet Mock](../docs/recipes/run-against-iqm-garnet-mock.md).

