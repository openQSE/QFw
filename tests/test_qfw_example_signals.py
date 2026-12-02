"""An example that is told to stop still cleans up after itself.

The example wrappers and their reservation driver are bash scripts whose
cleanup hangs on an EXIT trap. These tests run them against stand-ins for
qfw-setup, qfw-srun and qfw-teardown, stop them with a signal, and read what
the stand-ins recorded.
"""
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = REPOSITORY_ROOT / "examples"
sys.path.insert(0, str(EXAMPLES / "tests"))

from qfw_example_report import parse_console_records

STAND_INS = {
    "qfw-setup": """#!/bin/bash
mkdir -p "${FAKE_STATE}/run"
printf '%s\\n' "${FAKE_STATE}/run"
""",
    # The reservation driver's three uses of qfw-srun: reserve, the
    # application, and release.
    "qfw-srun": """#!/bin/bash
case " $* " in
	*" reserve "*)
		printf 'QFW_EXAMPLE_RESERVATION %s\\n' '{"kind": "reserve",
			"service_id": "qpm:stand-in", "ownership": "driver",
			"decision": {"reservation_id": "7"}}'
		;;
	*" release "*)
		echo release-started >> "${FAKE_STATE}/events"
		sleep "${FAKE_CLEANUP_SECONDS}"
		echo "release-done $*" >> "${FAKE_STATE}/events"
		;;
	*)
		echo application-started >> "${FAKE_STATE}/events"
		exec sleep 60
		;;
esac
""",
    "qfw-teardown": """#!/bin/bash
echo teardown-started >> "${FAKE_STATE}/events"
sleep "${FAKE_CLEANUP_SECONDS}"
echo teardown-done >> "${FAKE_STATE}/events"
""",
}

WRAPPER = """
set -euo pipefail
source examples/qfw_example_common.sh
qfw_example_begin signal-test
qfw_example_setup --profile local
qfw_example_srun_with_backend_reservation \\
	stand-in signal-test 2 1024 1 async_run application
"""

DRIVER = [
    "bash", "examples/qfw_slurm_driver.sh",
    "--backend", "stand-in", "--example", "signal-test", "--qubits", "2",
    "--", "application",
]


class Example:
    """One run of a script, in a process group of its own."""

    def __init__(self, tmp_path, command, cleanup_seconds="0.1"):
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        for name, text in STAND_INS.items():
            path = bin_dir / name
            path.write_text(text, encoding="utf-8")
            path.chmod(0o755)
        self.state = tmp_path / "state"
        self.state.mkdir()
        self.process = subprocess.Popen(
            command,
            cwd=REPOSITORY_ROOT,
            env={
                "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                "HOME": str(tmp_path),
                "QFW_EXAMPLES_DIR": str(EXAMPLES),
                "FAKE_STATE": str(self.state),
                "FAKE_CLEANUP_SECONDS": cleanup_seconds,
            },
            start_new_session=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.output = ""

    def events(self):
        try:
            text = (self.state / "events").read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        return [line.split()[0] for line in text.splitlines()]

    def wait_for(self, event):
        deadline = time.monotonic() + 30
        while event not in self.events():
            assert self.process.poll() is None, self.process.stdout.read()
            assert time.monotonic() < deadline, f"no {event}"
            time.sleep(0.01)

    def stop(self, signum, how):
        """Signal the process group once, or as timeout(1) does: the
        process, and then its group."""
        if how == "as timeout does":
            os.kill(self.process.pid, signum)
            pause = time.perf_counter() + 0.0003
            while time.perf_counter() < pause:
                pass
        os.killpg(self.process.pid, signum)

    def finish(self):
        try:
            self.output, _ = self.process.communicate(timeout=60)
        finally:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        return self.process.returncode

    def last_record(self, prefix):
        return parse_console_records(self.output, prefix)[-1]


@pytest.mark.parametrize("how", ["once", "as timeout does"])
@pytest.mark.parametrize("signum, status", [
    (signal.SIGTERM, 143),
    (signal.SIGHUP, 129),
])
def test_a_stopped_wrapper_releases_and_then_tears_down(
        tmp_path, signum, status, how):
    # Left to itself bash ends at once, its EXIT trap unrun, when one of
    # these signals comes twice, and timeout(1) sends it twice.
    example = Example(tmp_path, ["bash", "-c", WRAPPER])
    example.wait_for("application-started")

    example.stop(signum, how)

    assert example.finish() == status
    assert example.events() == [
        "application-started",
        "release-started", "release-done",
        "teardown-started", "teardown-done",
    ]
    finish = example.last_record("QFW_EXAMPLE_RESULT")
    assert (finish["event"], finish["status"], finish["rc"]) == (
        "finish", "error", status)


@pytest.mark.parametrize("how", ["once", "as timeout does"])
def test_a_stopped_driver_releases_its_reservation(tmp_path, how):
    example = Example(tmp_path, DRIVER)
    example.wait_for("application-started")

    example.stop(signal.SIGTERM, how)

    assert example.finish() == 143
    assert example.events() == [
        "application-started", "release-started", "release-done"]
    released = (example.state / "events").read_text(encoding="utf-8")
    assert "--reservation-id 7" in released
    finish = example.last_record("QFW_SLURM_DRIVER_RESULT")
    assert (finish["event"], finish["status"], finish["rc"]) == (
        "finish", "error", 143)


@pytest.mark.parametrize("cleanup", ["release-started", "teardown-started"])
def test_a_signal_that_comes_again_does_not_cut_the_cleanup_short(
        tmp_path, cleanup):
    example = Example(tmp_path, ["bash", "-c", WRAPPER], cleanup_seconds="1")
    example.wait_for("application-started")
    example.stop(signal.SIGTERM, "once")

    example.wait_for(cleanup)
    example.stop(signal.SIGTERM, "once")

    assert example.finish() == 143
    assert example.events() == [
        "application-started",
        "release-started", "release-done",
        "teardown-started", "teardown-done",
    ]
