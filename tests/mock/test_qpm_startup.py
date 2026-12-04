from types import SimpleNamespace

import importlib
import threading

import pytest


@pytest.mark.parametrize("module_name,provider,imports_qiskit", [
	("svc_iqm_qpm", "iqm", True),
	("svc_lib_qpm", "iqm", True),
	("svc_lib_qpm", "pasqal", False),
])
def test_qiskit_initializes_before_service_workers(
		monkeypatch, module_name, provider, imports_qiskit):
	service = importlib.import_module(module_name)
	events = []

	def load_qiskit():
		assert threading.current_thread() is threading.main_thread()
		events.append("qiskit")

	monkeypatch.setattr(service, "qiskit_circuit_formats", load_qiskit)
	monkeypatch.setattr(service.qpm_startup, "initialize_qpm_service",
		lambda *args, **kwargs: events.append("workers"))
	if module_name == "svc_lib_qpm":
		from svc_lib_qpm import descriptor
		monkeypatch.setattr(descriptor, "resolve_descriptor",
			lambda: {"provider": provider})

	service.initialize()
	assert events == (["qiskit", "workers"] if imports_qiskit else ["workers"])


def site_qpm_record():
	return {
		"service_id": "qpm:iqm:site-a",
		"service_name": "QPM",
		"service_type": "qfw.qpm",
		"runtime_id": "qpm-runtime-1",
		"peer_handle": "qpm-peer-1",
		"endpoint": {
			"address": "qpm-host",
			"listen_port": 9020,
			"pid": 101,
			"node_name": "qpm-node",
			"hostname": "qpm-node.example",
			"runtime_id": "qpm-runtime-1",
		},
		"api_bindings": [{
			"binding_name": "execution",
			"client_module": "api_qpm_execution",
			"client_class": "QPMExecution",
			"service_module": "svc_iqm_qpm.svc_qpm",
			"service_class": "QPM",
			"version": 1,
		}],
		"selector": {
			"resources": ["IQM-20q"],
			"aliases": ["iqm"],
		},
		"properties": {
			"provider": "iqm",
			"qpm_type": 1,
			"qpm_capabilities": 4,
		},
		"qpm_type": 1,
		"qpm_capabilities": 4,
	}


class FakeSiteDirSvc:
	def __init__(self):
		self.registrations = []

	def register_service(self, service_ep, context=None):
		context = dict(context or {})
		self.registrations.append((service_ep, context))
		return [{
			"service_id": context["service_id"],
			"service_type": context["service_type"],
			"runtime_id": service_ep.get_id(),
			"peer_handle": service_ep.blk_uuid,
			"generation": 1,
		}]


class FakeEndpoint:
	def __init__(self):
		self.name = "qpm-node"
		self.hostname = "qpm-node.example"
		self.remote_uuid = "qpm-runtime-1"
		self.blk_uuid = "qpm-peer-1"

	def get_id(self):
		return self.remote_uuid


class FakeDefw:
	def __init__(self, dirsvc=None, site_ready=None, site_dirsvc=None,
		     records=None, listener_ready=True, controller_ready=True,
		     endpoint=None):
		self.site_ready = set(site_ready or [])
		self.site_dirsvc = site_dirsvc
		self.dirsvc = dirsvc or (
			site_dirsvc if self.site_ready else None)
		self.records = list(records or [])
		self.listener_is_ready = listener_ready
		self.controller_is_ready = controller_ready
		self.endpoint = endpoint or FakeEndpoint()

	def qpm_site_service_records(self):
		return list(self.records)

	def qpm_site_registration_peer(self):
		return {
			"runtime_id": "qpm-runtime-1",
			"peer_handle": "qpm-peer-1",
			"endpoint": site_qpm_record()["endpoint"],
		}

	def qpm_site_registration_endpoint(self):
		return self.endpoint

	def qpm_listener_ready(self):
		return self.listener_is_ready

	def qpm_controller_ready(self):
		return self.controller_is_ready


def test_service_record_enriches_metadata_advertisement(monkeypatch):
	import util.qpm.startup as startup

	class Runtime:
		def __init__(self):
			self.me = self

		def my_endpoint(self):
			return FakeEndpoint()

	advertisement = site_qpm_record()
	advertisement.pop("runtime_id")
	advertisement.pop("peer_handle")
	advertisement.pop("endpoint")
	monkeypatch.setenv("QFW_QPM_SERVICE_ID", "qpm:iqm:configured")

	record = startup._service_record(Runtime(), advertisement)

	assert record["service_id"] == "qpm:iqm:configured"
	assert record["runtime_id"] == "qpm-runtime-1"
	assert record["peer_handle"] == "qpm-peer-1"
	assert record["service_type"] == "qfw.qpm"
	assert record["api_bindings"][0]["binding_name"] == "execution"
	assert record["capability"] == {}


def reset_qpm_state(uq):
	uq.qpm_initialized = False
	uq.qpm_shutdown = False
	uq.qpm_directory_registered = False


def test_qpm_startup_waits_for_dirsvc_by_default(monkeypatch):
	import util.qpm.startup as startup
	import util.qpm.util_qpm as uq

	reset_qpm_state(uq)
	started = []
	monkeypatch.setattr(
		startup,
		"_start_wait_thread",
		lambda defw_module, message, timeout=None: started.append(
			(defw_module, message, timeout)),
	)

	state = startup.initialize_qpm_service(FakeDefw(), "ready")

	assert state == "waiting-for-dirsvc"
	assert uq.qpm_initialized is False
	assert len(started) == 1


def test_qpm_startup_long_running_requires_site_directory(monkeypatch):
	import util.qpm.startup as startup
	import util.qpm.util_qpm as uq

	reset_qpm_state(uq)
	monkeypatch.setenv("QFW_QPM_OPERATION_MODE", "long-running")
	monkeypatch.delenv("QFW_SITE_DIRSVC_ENDPOINTS", raising=False)
	started = []
	monkeypatch.setattr(
		startup,
		"_start_wait_thread",
		lambda defw_module, message, timeout=None: started.append(message),
	)

	state = startup.initialize_qpm_service(FakeDefw(), "ready")

	assert state == "waiting-for-dirsvc"
	assert uq.qpm_initialized is False
	assert len(started) == 1


def test_qpm_startup_long_running_site_registration_waits(monkeypatch):
	import util.qpm.startup as startup
	import util.qpm.util_qpm as uq

	reset_qpm_state(uq)
	started = []
	site_dirsvc = FakeSiteDirSvc()
	monkeypatch.setenv("QFW_QPM_OPERATION_MODE", "long-running")
	monkeypatch.setenv("QFW_SITE_DIRSVC_ENDPOINTS", "site-a")
	monkeypatch.setattr(
		startup,
		"_start_wait_thread",
		lambda defw_module, message, timeout=None: started.append(
			(defw_module, message, timeout)),
	)

	state = startup.initialize_qpm_service(
		FakeDefw(
			site_ready=set(),
			site_dirsvc=site_dirsvc,
			records=[site_qpm_record()],
		),
		"ready",
	)

	assert state == "waiting-for-dirsvc"
	assert uq.qpm_initialized is False
	assert len(started) == 1
	assert site_dirsvc.registrations == []


def test_qpm_startup_long_running_site_registration_registers_payload(
		monkeypatch):
	import util.qpm.startup as startup
	import util.qpm.util_qpm as uq

	reset_qpm_state(uq)
	site_dirsvc = FakeSiteDirSvc()
	monkeypatch.setenv("QFW_QPM_OPERATION_MODE", "long-running")
	monkeypatch.setenv("QFW_SITE_DIRSVC_ENDPOINTS", "site-a")

	state = startup.initialize_qpm_service(
		FakeDefw(
			site_ready={"site-a"},
			site_dirsvc=site_dirsvc,
			records=[site_qpm_record()],
		),
		"ready",
	)

	assert state == "initialized"
	assert uq.qpm_initialized is True
	assert len(site_dirsvc.registrations) == 1
	registered_endpoint, context = site_dirsvc.registrations[0]
	assert registered_endpoint.get_id() == "qpm-runtime-1"
	assert context["service_type"] == "qfw.qpm"
	assert context["selector"]["resources"] == ["IQM-20q"]
	assert context["properties"]["provider"] == "iqm"
	assert context["api_bindings"][0]["binding_name"] == "execution"
	assert context["api_bindings"][0]["client_class"] == "QPMExecution"

	assert startup.operation_mode() == "long-running"


def test_qpm_startup_long_running_site_registration_uses_defw_api(
		monkeypatch):
	import util.qpm.startup as startup
	import util.qpm.util_qpm as uq

	reset_qpm_state(uq)
	site_dirsvc = FakeSiteDirSvc()
	endpoint = FakeEndpoint()
	monkeypatch.setenv("QFW_QPM_OPERATION_MODE", "long-running")
	monkeypatch.setenv("QFW_SITE_DIRSVC_ENDPOINTS", "site-a")

	state = startup.initialize_qpm_service(
		FakeDefw(
			site_ready={"site-a"},
			site_dirsvc=site_dirsvc,
			records=[site_qpm_record()],
			endpoint=endpoint,
		),
		"ready",
	)

	assert state == "initialized"
	assert uq.qpm_initialized is True
	assert len(site_dirsvc.registrations) == 1
	registered_endpoint, context = site_dirsvc.registrations[0]
	assert registered_endpoint is endpoint
	assert context["service_id"] == "qpm:iqm:site-a"
	assert context["service_type"] == "qfw.qpm"
	assert context["selector"]["aliases"] == ["iqm"]
	assert context["api_bindings"][0]["binding_name"] == "execution"
	assert context["properties"]["provider"] == "iqm"


def test_qpm_startup_restores_site_registration_after_dirsvc_reconnect(
		monkeypatch):
	import sys
	from types import SimpleNamespace

	import util.qpm.startup as startup
	import util.qpm.util_qpm as uq

	reset_qpm_state(uq)
	first_dirsvc = FakeSiteDirSvc()
	second_dirsvc = FakeSiteDirSvc()
	fake_defw = FakeDefw(
		site_ready={"site-a"},
		site_dirsvc=first_dirsvc,
		records=[site_qpm_record()],
	)
	monkeypatch.setenv("QFW_QPM_OPERATION_MODE", "long-running")
	monkeypatch.setenv("QFW_SITE_DIRSVC_ENDPOINTS", "site-a")
	monkeypatch.setitem(sys.modules, "defw_workers", SimpleNamespace(
		is_dirsvc_peer_event=lambda event:
			event.get("node_type") == "directory",
	))
	restore_requests = []
	monkeypatch.setattr(
		startup,
		"_start_registration_monitor",
		lambda defw_module: restore_requests.append(defw_module),
	)

	assert startup._ensure_site_registration(fake_defw) is True
	assert startup._ensure_site_registration(fake_defw) is True
	assert len(first_dirsvc.registrations) == 1

	startup._handle_defw_peer_lifecycle_event(fake_defw, {
		"event_type": "PEER_LOST",
		"node_type": "directory",
	})
	assert getattr(fake_defw, startup.SITE_REGISTRATION_STATE_ATTR) == {}
	assert restore_requests == [fake_defw]

	fake_defw.dirsvc = second_dirsvc
	assert startup._ensure_site_registration(fake_defw) is True
	assert len(first_dirsvc.registrations) == 1
	assert len(second_dirsvc.registrations) == 1


def test_qpm_startup_restores_site_registration_when_reconnect_event_is_missed(
		monkeypatch):
	import util.qpm.startup as startup
	import util.qpm.util_qpm as uq

	reset_qpm_state(uq)
	first_dirsvc = FakeSiteDirSvc()
	second_dirsvc = FakeSiteDirSvc()
	fake_defw = FakeDefw(
		site_ready={"site-a"},
		site_dirsvc=first_dirsvc,
		records=[site_qpm_record()],
	)
	monkeypatch.setenv("QFW_QPM_OPERATION_MODE", "long-running")
	monkeypatch.setenv("QFW_SITE_DIRSVC_ENDPOINTS", "site-a")

	assert startup._ensure_site_registration(fake_defw) is True
	assert len(first_dirsvc.registrations) == 1

	# DEFw replaces this proxy after reconnecting. The persistent monitor must
	# notice the new client even when a peer event races with listener setup.
	fake_defw.dirsvc = second_dirsvc
	assert startup._ensure_site_registration(fake_defw) is True

	assert len(first_dirsvc.registrations) == 1
	assert len(second_dirsvc.registrations) == 1


def test_qpm_startup_restores_local_registration_after_dirsvc_reconnect(
		monkeypatch):
	import sys
	from types import SimpleNamespace

	import util.qpm.startup as startup
	import util.qpm.util_qpm as uq

	reset_qpm_state(uq)
	first_dirsvc = FakeSiteDirSvc()
	second_dirsvc = FakeSiteDirSvc()
	fake_defw = FakeDefw(
		dirsvc=first_dirsvc,
		records=[site_qpm_record()],
	)
	monkeypatch.delenv("QFW_QPM_OPERATION_MODE", raising=False)
	monkeypatch.delenv("QFW_SITE_DIRSVC_ENDPOINTS", raising=False)
	monkeypatch.setitem(sys.modules, "defw_workers", SimpleNamespace(
		is_dirsvc_peer_event=lambda event:
			event.get("node_type") == "directory",
	))
	restore_requests = []
	monkeypatch.setattr(
		startup,
		"_start_registration_monitor",
		lambda defw_module: restore_requests.append(defw_module),
	)

	assert startup._ensure_local_registration(fake_defw) is True
	assert startup._ensure_local_registration(fake_defw) is True
	assert len(first_dirsvc.registrations) == 1
	assert uq.qpm_directory_registered is True

	startup._handle_defw_peer_lifecycle_event(fake_defw, {
		"event_type": "PEER_LOST",
		"node_type": "directory",
	})
	assert getattr(
		fake_defw, startup.LOCAL_REGISTRATION_STATE_ATTR) == {}
	assert uq.qpm_directory_registered is False
	assert restore_requests == [fake_defw]

	fake_defw.dirsvc = second_dirsvc
	assert startup._ensure_local_registration(fake_defw) is True
	assert len(second_dirsvc.registrations) == 1
	assert uq.qpm_directory_registered is True


class CountingQPM:
	"""A service class whose query() counts how often the QPM asked it."""
	queries = 0

	def __init__(self, start=False):
		pass

	def query(self):
		CountingQPM.queries += 1
		advertisement = site_qpm_record()
		for key in ("runtime_id", "peer_handle", "endpoint"):
			advertisement.pop(key)
		return advertisement


class QueriedDefw(FakeDefw):
	"""A defw module without ready-made records: the advertisement comes
	from the service's query(), the way it does on a real QPM."""
	qpm_site_service_records = None
	services = [("qpm", SimpleNamespace(
		svc_info={"name": "QPM"}, service_classes=[CountingQPM]))]

	def __init__(self, **kwargs):
		super().__init__(**kwargs)
		# The advertisement is enriched from the runtime's own endpoint.
		self.me = SimpleNamespace(my_endpoint=lambda: self.endpoint)


def test_qpm_startup_site_registration_monitor_does_not_query_while_registered(
		monkeypatch):
	import util.qpm.startup as startup
	import util.qpm.util_qpm as uq

	reset_qpm_state(uq)
	CountingQPM.queries = 0
	first_dirsvc = FakeSiteDirSvc()
	second_dirsvc = FakeSiteDirSvc()
	fake_defw = QueriedDefw(site_ready={"site-a"}, site_dirsvc=first_dirsvc)
	monkeypatch.setenv("QFW_QPM_OPERATION_MODE", "long-running")
	monkeypatch.setenv("QFW_SITE_DIRSVC_ENDPOINTS", "site-a")

	assert startup._ensure_site_registration(fake_defw) is True
	assert CountingQPM.queries == 1
	assert len(first_dirsvc.registrations) == 1
	# The monitor asks once a second. While the registration holds, the
	# answer is a lookup: a service's query() logs its whole description
	# at debug, and running it every second filled every QPM's log, and
	# the logs tier, with it.
	for _ in range(5):
		assert startup._ensure_site_registration(fake_defw) is True
		assert uq.qpm_directory_registered is True
	assert CountingQPM.queries == 1
	assert len(first_dirsvc.registrations) == 1
	# A directory that came back is one more query and one registration.
	fake_defw.dirsvc = second_dirsvc
	assert startup._ensure_site_registration(fake_defw) is True
	assert CountingQPM.queries == 2
	assert len(second_dirsvc.registrations) == 1
	assert uq.qpm_directory_registered is True


def test_qpm_startup_local_registration_monitor_does_not_query_while_registered(
		monkeypatch):
	import util.qpm.startup as startup
	import util.qpm.util_qpm as uq

	reset_qpm_state(uq)
	CountingQPM.queries = 0
	first_dirsvc = FakeSiteDirSvc()
	second_dirsvc = FakeSiteDirSvc()
	fake_defw = QueriedDefw(dirsvc=first_dirsvc)
	monkeypatch.delenv("QFW_QPM_OPERATION_MODE", raising=False)
	monkeypatch.delenv("QFW_SITE_DIRSVC_ENDPOINTS", raising=False)

	assert startup._ensure_local_registration(fake_defw) is True
	assert CountingQPM.queries == 1
	for _ in range(5):
		assert startup._ensure_local_registration(fake_defw) is True
		assert uq.qpm_directory_registered is True
	assert CountingQPM.queries == 1
	assert len(first_dirsvc.registrations) == 1
	fake_defw.dirsvc = second_dirsvc
	assert startup._ensure_local_registration(fake_defw) is True
	assert CountingQPM.queries == 2
	assert len(second_dirsvc.registrations) == 1


def test_qpm_startup_ignores_non_directory_peer_events(monkeypatch):
	import sys
	from types import SimpleNamespace

	import util.qpm.startup as startup
	import util.qpm.util_qpm as uq

	reset_qpm_state(uq)
	site_dirsvc = FakeSiteDirSvc()
	fake_defw = FakeDefw(
		site_ready={"site-a"},
		site_dirsvc=site_dirsvc,
		records=[site_qpm_record()],
	)
	monkeypatch.setenv("QFW_QPM_OPERATION_MODE", "long-running")
	monkeypatch.setenv("QFW_SITE_DIRSVC_ENDPOINTS", "site-a")
	monkeypatch.setitem(sys.modules, "defw_workers", SimpleNamespace(
		is_dirsvc_peer_event=lambda event:
			event.get("node_type") == "directory",
	))
	restore_requests = []
	monkeypatch.setattr(
		startup,
		"_start_registration_monitor",
		lambda defw_module: restore_requests.append(defw_module),
	)

	assert startup._ensure_site_registration(fake_defw) is True
	startup._handle_defw_peer_lifecycle_event(fake_defw, {
		"event_type": "PEER_LOST",
		"node_type": "service",
	})

	assert "site-a" in getattr(
		fake_defw, startup.SITE_REGISTRATION_STATE_ATTR)
	assert restore_requests == []


def test_qpm_startup_registration_records_lifecycle_telemetry(monkeypatch):
	import util.qpm.startup as startup
	import util.qpm.util_qpm as uq
	from util.qpm.controller import (
		_clear_target_controllers_for_tests,
		controller_config,
		get_target_controller,
	)

	reset_qpm_state(uq)
	_clear_target_controllers_for_tests()
	site_dirsvc = FakeSiteDirSvc()
	controller = get_target_controller(
		controller_config(None, target_id="startup-target"),
		1,
		admission_context_factory=lambda threading_mode: object(),
		scheduler_context_factory=(
			lambda threading_mode, target_id=None: object()),
	)
	record = site_qpm_record()
	record["properties"]["controller_target_id"] = "startup-target"
	monkeypatch.setenv("QFW_QPM_OPERATION_MODE", "long-running")
	monkeypatch.setenv("QFW_SITE_DIRSVC_ENDPOINTS", "site-a")

	state = startup.initialize_qpm_service(
		FakeDefw(
			site_ready={"site-a"},
			site_dirsvc=site_dirsvc,
			records=[record],
		),
		"ready",
	)
	telemetry = controller.service_lifecycle_telemetry()
	registration = next(
		item for item in telemetry["lifecycle_events"]
		if item["event"] == "service-registration")

	assert state == "initialized"
	assert registration["source"] == "defw-directory"
	assert registration["details"]["service_id"] == "qpm:iqm:site-a"
	assert registration["details"]["directory_endpoint"] == "site-a"


def test_qpm_startup_records_real_defw_directory_lifecycle(monkeypatch):
	import time

	import defw_directory
	import util.qpm.startup as startup
	import util.qpm.util_qpm as uq
	from util.qpm.controller import (
		_clear_target_controllers_for_tests,
		controller_config,
		get_target_controller,
	)

	reset_qpm_state(uq)
	_clear_target_controllers_for_tests()
	controller = get_target_controller(
		controller_config(None, target_id="directory-target"),
		1,
		admission_context_factory=lambda threading_mode: object(),
		scheduler_context_factory=(
			lambda threading_mode, target_id=None: object()),
	)
	directory = defw_directory.Directory(retention_seconds=0.01)
	monkeypatch.setattr(defw_directory, "directory", directory)
	record = site_qpm_record()
	record["properties"]["controller_target_id"] = "directory-target"
	monkeypatch.delenv("QFW_QPM_OPERATION_MODE", raising=False)
	local_dirsvc = FakeSiteDirSvc()

	state = startup.initialize_qpm_service(
		FakeDefw(dirsvc=local_dirsvc, records=[record]),
		"ready",
	)
	registered = defw_directory.register_service(record)
	defw_directory.apply_peer_event({
		"event_type": "PEER_LOST",
		"peer_handle": registered["peer_handle"],
		"remote_runtime_id": registered["runtime_id"],
		"reason": "heartbeat-timeout",
		"timestamp": time.time() + 1,
	})
	restart = site_qpm_record()
	restart["runtime_id"] = "qpm-runtime-2"
	restart["peer_handle"] = "qpm-peer-2"
	restart["endpoint"]["runtime_id"] = "qpm-runtime-2"
	restart["properties"]["controller_target_id"] = "directory-target"
	restarted = defw_directory.register_service(restart)
	defw_directory.deregister_service(
		restarted["service_id"],
		restarted["runtime_id"],
		restarted["generation"],
	)
	defw_directory.purge_expired(now=time.time() + 2)

	telemetry = controller.service_lifecycle_telemetry()
	events = [record["event"] for record in telemetry["lifecycle_events"]]
	audit_events = [record["event"] for record in telemetry["audit_records"]]
	peer_lost = next(
		record for record in telemetry["lifecycle_events"]
		if record["event"] == "peer-lost")
	generation_change = next(
		record for record in telemetry["lifecycle_events"]
		if record["event"] == "generation-change")

	assert state == "initialized"
	for event in (
			"service-registration",
			"peer-lost",
			"service-timeout",
			"service-restart",
			"generation-change",
			"service-deregistration",
			"retention-purge"):
		assert event in events
		assert event in audit_events
	assert peer_lost["reason"] == "heartbeat-timeout"
	assert generation_change["details"]["previous_generation"] == 1
	assert generation_change["details"]["current_generation"] == 2


def test_qpm_startup_site_registration_waits_for_listener_before_registering(
		monkeypatch):
	import util.qpm.startup as startup
	import util.qpm.util_qpm as uq

	reset_qpm_state(uq)
	started = []
	site_dirsvc = FakeSiteDirSvc()
	fake_defw = FakeDefw(
		site_ready={"site-a"},
		site_dirsvc=site_dirsvc,
		records=[site_qpm_record()],
		listener_ready=False,
	)
	monkeypatch.setenv("QFW_QPM_OPERATION_MODE", "long-running")
	monkeypatch.setenv("QFW_SITE_DIRSVC_ENDPOINTS", "site-a")
	monkeypatch.setattr(
		startup,
		"_start_wait_thread",
		lambda defw_module, message, timeout=None: started.append(
			(defw_module, message, timeout)),
	)

	state = startup.initialize_qpm_service(fake_defw, "ready")

	assert state == "waiting-for-listener"
	assert uq.qpm_initialized is False
	assert len(started) == 1
	assert site_dirsvc.registrations == []

	fake_defw.listener_is_ready = True
	state = startup.initialize_qpm_service(fake_defw, "ready")

	assert state == "initialized"
	assert uq.qpm_initialized is True
	assert len(site_dirsvc.registrations) == 1


def test_qpm_startup_site_registration_waits_for_controller_before_registering(
		monkeypatch):
	import util.qpm.startup as startup
	import util.qpm.util_qpm as uq

	reset_qpm_state(uq)
	started = []
	site_dirsvc = FakeSiteDirSvc()
	fake_defw = FakeDefw(
		site_ready={"site-a"},
		site_dirsvc=site_dirsvc,
		records=[site_qpm_record()],
		controller_ready=False,
	)
	monkeypatch.setenv("QFW_QPM_OPERATION_MODE", "long-running")
	monkeypatch.setenv("QFW_SITE_DIRSVC_ENDPOINTS", "site-a")
	monkeypatch.setattr(
		startup,
		"_start_wait_thread",
		lambda defw_module, message, timeout=None: started.append(
			(defw_module, message, timeout)),
	)

	state = startup.initialize_qpm_service(fake_defw, "ready")
	assert state == "waiting-for-controller"
	assert uq.qpm_initialized is False
	assert len(started) == 1
	assert startup.controller_ready(fake_defw) is False
	assert site_dirsvc.registrations == []

	fake_defw.controller_is_ready = True
	state = startup.initialize_qpm_service(fake_defw, "ready")

	assert state == "initialized"
	assert uq.qpm_initialized is True
	assert len(site_dirsvc.registrations) == 1


def test_qpm_startup_reports_listener_health_before_registration(monkeypatch):
	import util.qpm.startup as startup
	import util.qpm.util_qpm as uq

	reset_qpm_state(uq)
	started = []
	fake_defw = FakeDefw(listener_ready=False, controller_ready=True)
	monkeypatch.delenv("QFW_SITE_DIRSVC_ENDPOINTS", raising=False)
	monkeypatch.setattr(
		startup,
		"_start_wait_thread",
		lambda defw_module, message, timeout=None: started.append(
			(defw_module, message, timeout)),
	)

	state = startup.initialize_qpm_service(fake_defw, "ready")
	assert state == "waiting-for-listener"
	assert uq.qpm_initialized is False
	assert len(started) == 1
	assert startup.listener_ready(fake_defw) is False
	assert startup.controller_ready(fake_defw) is True


def test_qpm_startup_wait_for_startup_times_out(monkeypatch):
	import util.qpm.startup as startup
	import util.qpm.util_qpm as uq

	reset_qpm_state(uq)
	monkeypatch.setenv("QFW_QPM_OPERATION_MODE", "long-running")
	monkeypatch.setenv("QFW_SITE_DIRSVC_ENDPOINTS", "site-a")

	startup.wait_for_startup(FakeDefw(), "ready", timeout=0)

	assert uq.qpm_initialized is False


class UnbuildableQPM:
	def __init__(self, start=False):
		from defw_exception import DEFwExecutionError
		raise DEFwExecutionError(
			"aer needs a device-id or num-qubits for its width")


class UnbuildableDefw(QueriedDefw):
	services = [("qpm", SimpleNamespace(
		svc_info={"name": "QPM"}, service_classes=[UnbuildableQPM]))]


def test_a_qpm_whose_service_cannot_be_built_exits_with_the_reason(
		monkeypatch, capfd):
	import util.qpm.startup as startup
	import util.qpm.util_qpm as uq

	reset_qpm_state(uq)
	monkeypatch.delenv("QFW_QPM_OPERATION_MODE", raising=False)
	monkeypatch.delenv("QFW_SITE_DIRSVC_ENDPOINTS", raising=False)

	shut_down = []

	def exit_process(status):
		raise SystemExit((status, list(shut_down)))
	monkeypatch.setattr(startup.os, "_exit", exit_process)
	monkeypatch.setattr(
		startup.logging, "shutdown", lambda: shut_down.append(True))

	with pytest.raises(SystemExit) as exited:
		startup._ensure_local_registration(
			UnbuildableDefw(dirsvc=FakeSiteDirSvc()))

	assert exited.value.code == (1, [True])
	assert capfd.readouterr().err == (
		f"{__name__}.UnbuildableQPM cannot be built: "
		"aer needs a device-id or num-qubits for its width\n")
