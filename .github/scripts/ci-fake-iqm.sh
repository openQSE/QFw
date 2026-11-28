#!/usr/bin/env bash
# .github/scripts/ci-fake-iqm.sh — CI/local run of one circuit on DEFw.
#
# Called by CI:  .github/workflows/test-reusable.yml ("Run a circuit through
#                a directory service and a QPM" step)
# Run locally:   ./.github/scripts/ci-fake-iqm.sh <QFw install prefix>
#
# Dependencies:  a QFw installed with its DEFw (cmake --install), and
#                pip install qiskit beside what that build installed
#
# Runs the fake IQM example in the local profile. qfw-setup starts a
# directory service and the fake IQM QPM on this host, the example reserves
# the QPM, sends it a four-qubit circuit and releases the reservation, and
# qfw-teardown stops both. Nothing stands in for DEFw here: the services are
# the programs the install holds. The fake QPM simulates nothing and answers
# all zeros for every shot, so the counts are checked exactly.
set -e

if [[ $# -ne 1 || ! -r "$1/bin/qfw-activate" ]]; then
	echo "usage: $0 <QFw install prefix>" >&2
	exit 2
fi

work="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/qfw-ci-fake-iqm.XXXXXX")"

# What a failed run leaves to read. The example copies its services' logs
# out before it removes its run directory. An example that the time limit
# below stops does not always get that far: timeout signals it twice, and
# bash skips its exit trap when the second signal comes before it has acted
# on the first. Its services then still run and its run is still marked as
# the current one, so they are stopped here and their logs are read where
# they were written.
finish() {
	local rc=$?
	local log
	if [[ -s "${work}/runs/current" ]]; then
		qfw-teardown --keep-run-dir \
			--run-dir "${work}/runs/$(<"${work}/runs/current")" || true
	fi
	if [[ "${rc}" -ne 0 ]]; then
		while IFS= read -r log; do
			echo "--- ${log#"${work}"/} ---"
			tail -n 60 "${log}"
		done < <(find "${work}" -type f -name '*.log' -size +0c | sort)
	fi
	rm -rf "${work}"
}
trap finish EXIT

# shellcheck source=/dev/null
source "$1/bin/qfw-activate"
export QFW_RUN_BASE_DIR="${work}/runs"
# The packaged site.yaml puts the site directory's connection file under
# QFW_SHARED_ROOT. The local profile never reads that file, but QFw refuses
# a configuration that names an unset variable.
export QFW_SHARED_ROOT="${work}/shared"
export QFW_EXAMPLE_LOG_ARCHIVE_DIR="${work}/logs"
export QFW_EXAMPLE_RESULT_FILE="${work}/result.jsonl"

# The run takes seconds. One that hangs is stopped here, so that its
# services' logs are printed. The job's own time limit would end it with
# nothing to read. timeout stops the example and its application. The
# services run in sessions of their own, and finish stops them when the
# example did not.
echo "--- fake IQM example ---"
timeout -k 30 300 \
	"${QFW_SHARE_DIR}/examples/qfw_qiskit_simple.sh" --backend fake-iqm 4

echo "--- counts ---"
python3 - "${QFW_EXAMPLE_RESULT_FILE}" <<'PY'
import json
import sys

expected = {"0000": 1024}
with open(sys.argv[1], encoding="utf-8") as stream:
    records = [json.loads(line) for line in stream if line.strip()]
counts = [
    record["metrics"]["counts"] for record in records
    if record.get("kind") == "example"]
if counts != [expected]:
    raise SystemExit(f"expected one result with counts {expected}, got {counts}")
print(counts[0])
PY

echo "ci-fake-iqm passed."
