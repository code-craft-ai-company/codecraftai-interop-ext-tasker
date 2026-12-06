import tempfile

import ccai.testbase as testbase

from ccai.errors.exceptions import AbstractMethodError, ConfigurationError, SemanticError
from ccai.interop.protocols.tasker.taskercontroller import ClientTaskerController, ProcessTaskerController, TaskerController
from ccai.interop.protocols.tasker.taskernode import TaskerClientNode, TaskerNode
from ccai.interop.protocols.tasker.tasking import TaskingIdentity, Tasking
from ccai.interop.protocols.tasker.taskingevent import TaskingEvent
from ccai.interop.protocols.tasker.taskeraspects import TaskerAspects
from ccai.testbase.mocking import create_class_patch, create_module_patch
from ccai.testbase.results.model.taskingresult import TaskingResult
import time


class DummyNode:
    def __init__(self):
        self.calls = []

    def execute_tasking(self, *, module_name, tasking_name, parent_id=None, summary_progress=None, aspects=None, **kwargs):
        self.calls.append((module_name, tasking_name, parent_id, summary_progress, aspects, kwargs))
        return f"promise-{tasking_name}"

    def reinitialize_logging(self, **kwargs):
        self.log_params = kwargs
        return


class DummyPromise:
    def __init__(self, events_when=None, complete_after=1, result=None):
        self._events_when = events_when or {}
        self._complete_after = complete_after
        self._iteration = 0
        if result is None:
            result = TaskingResult("id", "name", "parent", "worker")
        self._result = result

    def get_events(self):
        return self._events_when.get(self._iteration, [])

    def is_task_complete(self):
        complete = self._iteration >= self._complete_after
        self._iteration += 1
        return complete

    def get_result(self):
        return self._result


def test_execute_tasking_variants() -> None:
    controller = TaskerController()
    node1 = DummyNode()
    node2 = DummyNode()
    controller._tasker_nodes = [node1, node2]

    identity = TaskingIdentity("mod", "Task")
    plist = controller.execute_tasking_on_all_nodes(tasking=identity, parent_id="p1", summary_progress="sum", aspects="asp", extra=1)
    testbase.assert_equal(plist, ["promise-Task", "promise-Task"])
    testbase.assert_equal(node1.calls[0][0], "mod")
    testbase.assert_equal(node1.calls[0][1], "Task")
    testbase.assert_equal(node1.calls[0][2], "p1")
    testbase.assert_equal(node1.calls[0][3], "sum")
    testbase.assert_equal(node1.calls[0][4], "asp")
    testbase.assert_equal(node1.calls[0][5], {"extra": 1})

    class SampleTask(Tasking):
        pass

    SampleTask.__module__ = "dummy"

    controller.execute_tasking_on_node(node1, tasking=SampleTask, parent_id="p2")
    testbase.assert_equal(node1.calls[1][0], "dummy")
    testbase.assert_equal(node1.calls[1][1], "SampleTask")
    testbase.assert_equal(node1.calls[1][2], "p2")
    return


def test_wait_for_any_to_event_success() -> None:
    aspects = TaskerAspects(completion_timeout=0.2, completion_interval=0.0)
    controller = TaskerController(aspects=aspects)

    evt = TaskingEvent("t1", "DONE")
    p1 = DummyPromise(events_when={1: [evt]}, complete_after=1)
    p2 = DummyPromise(events_when={}, complete_after=3)

    with create_module_patch(time, "sleep") as slp:
        slp.configure(return_value=None)
        evts = controller.wait_for_any_to_event("DONE", [p1, p2], aspects)
    testbase.assert_equal(evts, [evt])
    return


def test_wait_for_any_to_event_error_when_task_complete_without_event() -> None:
    aspects = TaskerAspects(completion_timeout=0.1, completion_interval=0.0)
    controller = TaskerController(aspects=aspects)

    p1 = DummyPromise(events_when={}, complete_after=1)
    err = None
    with create_module_patch(time, "sleep") as slp:
        slp.configure(return_value=None)
        try:
            controller.wait_for_any_to_event("X", [p1], aspects)
        except RuntimeError as exc:
            err = exc
    testbase.assert_equal(isinstance(err, RuntimeError), True)
    return


def test_wait_for_tasking_results_returns_results() -> None:
    aspects = TaskerAspects(completion_timeout=0.2, completion_interval=0.0)
    controller = TaskerController(aspects=aspects)

    r1 = TaskingResult("id1", "t1", "p", "w")
    r2 = TaskingResult("id2", "t2", "p", "w")

    p1 = DummyPromise(complete_after=1, result=r1)
    p2 = DummyPromise(complete_after=2, result=r2)

    with create_module_patch(time, "sleep") as slp:
        slp.configure(return_value=None)
        results = controller.wait_for_tasking_results([p1, p2], aspects)

    testbase.assert_equal(results, [r1, r2])
    return


class FakeNetworkClient:
    """
        A network client exposing the ``ipaddr`` that :class:`ClientTaskerController` reads.
    """

    def __init__(self, ipaddr: str):
        self.ipaddr = ipaddr
        return


def test_base_start_tasker_network_accepts_the_clients_parameter() -> None:
    """
        The abstract ``TaskerController.start_tasker_network`` declares the optional ``clients`` parameter that
        the client controller override uses, so a call through the base type reaches the abstract method error
        instead of failing with a TypeError for the unexpected argument.
    """
    controller = TaskerController()

    raised = None
    try:
        controller.start_tasker_network([FakeNetworkClient("1.2.3.4")], output_directory="/tmp/out")
    except AbstractMethodError as xcpt:
        raised = xcpt

    testbase.assert_true(raised is not None, "AbstractMethodError raised by the abstract start_tasker_network")
    testbase.assert_true("start_tasker_network" in str(raised), "the error names the method to overload")
    return


def test_client_start_tasker_network_without_clients_raises_semantic_error() -> None:
    """
        ``ClientTaskerController.start_tasker_network`` still requires its clients; calling it without them
        raises a SemanticError that names the parameter and leaves the network unstarted.
    """
    controller = ClientTaskerController()

    raised = None
    try:
        controller.start_tasker_network()
    except SemanticError as xcpt:
        raised = xcpt

    testbase.assert_true(raised is not None, "SemanticError raised when 'clients' is missing")
    testbase.assert_true("'clients'" in str(raised), "the error names the missing 'clients' parameter")
    testbase.assert_equal(controller._network_started, False)
    testbase.assert_equal(controller.tasker_nodes, [])
    return


def test_client_start_tasker_network_opens_a_session_per_client() -> None:
    """
        The positional ``clients`` call used by existing callers still starts a node for every client.
    """
    controller = ClientTaskerController()
    clients = [FakeNetworkClient("10.0.0.1"), FakeNetworkClient("10.0.0.2")]

    opened = []

    with (
        create_class_patch(TaskerClientNode, "session_open") as mock_open,
        create_class_patch(TaskerClientNode, "session_close_all") as mock_close_all,
    ):
        mock_open.configure(side_effect=lambda **kwargs: opened.append(kwargs))
        mock_close_all.configure(return_value=None)
        controller.start_tasker_network(clients, output_directory="/tmp/out")

    # MYT-355: the controller takes each node over by closing the sessions left behind on it first.
    testbase.assert_equal(mock_close_all.call_count, 2)

    testbase.assert_equal(controller._network_started, True)
    testbase.assert_equal([node.ipaddr for node in controller.tasker_nodes], ["10.0.0.1", "10.0.0.2"])
    testbase.assert_equal([entry["worker"] for entry in opened], ["10.0.0.1", "10.0.0.2"])
    testbase.assert_equal([entry["wref"] for entry in opened], ["0", "1"])
    testbase.assert_equal([entry["output_directory"] for entry in opened], ["/tmp/out", "/tmp/out"])
    return


def test_process_controller_spawns_servers_on_loopback() -> None:
    """
        MYT-001: :class:`ProcessTaskerController` only talks to its own child processes, which run
        unauthenticated servers, so it must ask for a loopback endpoint rather than ``0.0.0.0``.
    """
    from ccai.interop.protocols.tasker import taskercontroller as taskercontroller_module

    endpoints = []

    def capture_endpoint(svc_endpoint, logging_directory=None, **kwargs):
        endpoints.append(svc_endpoint)
        raise RuntimeError("endpoint captured")

    controller = ProcessTaskerController(logging_directory=tempfile.mkdtemp(prefix="tasker-test-"))

    with create_module_patch(taskercontroller_module, "spawn_tasking_server_process") as mock_spawn:
        mock_spawn.configure(side_effect=capture_endpoint)
        try:
            controller.start_tasker_network(node_count=1)
        except RuntimeError:
            pass

    testbase.assert_equal(endpoints, [("127.0.0.1", 0)])
    return


def test_process_controller_network_runs_on_loopback_and_stops_its_servers() -> None:
    """
        MYT-001: the local tasker network still works when bound to loopback, and
        ``stop_tasker_network`` shuts the server processes down so no listener outlives it.
    """
    controller = ProcessTaskerController(logging_directory=tempfile.mkdtemp(prefix="tasker-test-"))

    svr_managers = []
    try:
        controller.start_tasker_network(node_count=1)
        svr_managers = list(controller._svr_manager)
        endpoints = [proxy.get_service_endpoint()[0] for proxy in controller._svr_proxies]
        node_addrs = [node.ipaddr for node in controller.tasker_nodes]
    finally:
        controller.stop_tasker_network()

    testbase.assert_equal(endpoints, ["127.0.0.1"])
    testbase.assert_equal(node_addrs, ["127.0.0.1"])
    testbase.assert_equal([mgr._process.is_alive() for mgr in svr_managers], [False])
    testbase.assert_equal(controller._svr_manager, [])
    return


class FakeTlsCredential:
    """
        A landscape credential entry carrying the controller's mutual-TLS material.
    """

    identifier = "tasker-tls"
    certfile = "/certs/controller.crt"
    keyfile = "/certs/controller.key"
    ca_certs = "/certs/ca.crt"


def test_client_controller_uses_the_tls_credential_for_its_nodes() -> None:
    """
        MYT-041: the controller's TLS material comes from a landscape credential entry and is used by every
        node it starts.
    """
    controller = ClientTaskerController(tls_credential=FakeTlsCredential())
    clients = [FakeNetworkClient("10.0.0.1")]

    with (
        create_class_patch(TaskerClientNode, "session_open") as mock_open,
        create_class_patch(TaskerClientNode, "session_close_all") as mock_close_all,
    ):
        mock_open.configure(return_value="SID")
        mock_close_all.configure(return_value=None)
        controller.start_tasker_network(clients)

    material = controller.tasker_nodes[0].tls_material
    testbase.assert_equal(material.certfile, "/certs/controller.crt")
    testbase.assert_equal(material.keyfile, "/certs/controller.key")
    testbase.assert_equal(material.ca_certs, "/certs/ca.crt")
    return


def test_client_controller_rejects_an_incomplete_tls_credential() -> None:
    """
        MYT-041: a credential entry without the CA bundle is a configuration error.
    """
    class NoCaCredential:
        identifier = "tasker-tls"
        certfile = "/certs/controller.crt"
        keyfile = "/certs/controller.key"

    err = None
    try:
        ClientTaskerController(tls_credential=NoCaCredential())
    except ConfigurationError as cerr:
        err = cerr

    testbase.assert_true(err is not None, "ConfigurationError raised for the incomplete credential")
    testbase.assert_true("ca_certs" in str(err), "the error names the missing value")
    return


class RecordingRoot:
    def __init__(self):
        self.calls = []

    def reinitialize_logging(self, **kwargs):
        self.calls.append(kwargs)
        return


class RecordingClient:
    def __init__(self, root):
        self.root = root
        self.closed = False

    def close(self):
        self.closed = True
        return


def test_reinitialize_logging_on_nodes_forwards_the_service_logging_settings() -> None:
    """
        MYT-350: reinitialize_logging_on_nodes no longer passes keywords TaskerNode does not accept; the
        unsupported tasking log settings are rejected.
    """
    controller = TaskerController()
    node = TaskerNode("127.0.0.1", 1)
    root = RecordingRoot()
    node._create_connection = lambda: RecordingClient(root)
    controller._tasker_nodes.append(node)

    controller.reinitialize_logging_on_nodes(logging_directory="/tmp/x", logging_level=10)

    testbase.assert_equal(root.calls, [{"logging_directory": "/tmp/x", "logging_level": 10}])

    err = None
    try:
        controller.reinitialize_logging_on_nodes(taskings_log_directory="/tmp/t")
    except SemanticError as serr:
        err = serr
    testbase.assert_true(err is not None, "SemanticError raised for the unsupported tasking log settings")
    return


class FinishedWithoutEventPromise:
    """
        A promise whose tasking finished (errored) without posting the awaited event.
    """

    tasking_id = "t1"

    def __init__(self, events=None):
        self._events = events or []

    def get_events(self):
        return self._events

    def is_task_complete(self):
        return True

    def get_result(self):
        return TaskingResult("t1", "name", "parent", "worker")


def test_wait_for_all_to_event_fails_fast_on_a_finished_tasking() -> None:
    """
        MYT-351: wait_for_all_to_event stops waiting for a tasking that finished without the event and raises a
        RuntimeError with its result, instead of polling to the (default 7 day) timeout.
    """
    controller = TaskerController()
    aspects = TaskerAspects(completion_timeout=2, completion_interval=0.1)

    started = time.time()
    err = None
    try:
        controller.wait_for_all_to_event("ready", [FinishedWithoutEventPromise()], aspects=aspects)
    except RuntimeError as rerr:
        err = rerr
    elapsed = time.time() - started

    testbase.assert_true(isinstance(err, RuntimeError) and not isinstance(err, TimeoutError),
                         "a RuntimeError is raised for the finished tasking")
    testbase.assert_lessthan(elapsed, 1.0, "the error is raised without waiting for the timeout")
    return


def test_wait_for_any_to_event_fails_on_a_tasking_finished_with_other_events() -> None:
    """
        MYT-351: wait_for_any_to_event also stops for a finished tasking that posted other events, not only
        for one that posted none.
    """
    controller = TaskerController()
    aspects = TaskerAspects(completion_timeout=2, completion_interval=0.1)

    promise = FinishedWithoutEventPromise(events=[TaskingEvent("t1", "other")])

    err = None
    try:
        controller.wait_for_any_to_event("ready", [promise], aspects=aspects)
    except RuntimeError as rerr:
        err = rerr

    testbase.assert_true(isinstance(err, RuntimeError) and not isinstance(err, TimeoutError),
                         "a RuntimeError is raised for the finished tasking")
    return


def test_tasker_clients_on_a_process_controller() -> None:
    """
        MYT-734: tasker_clients skips the local nodes of a ProcessTaskerController, which have no client.
    """
    controller = ProcessTaskerController()
    controller._tasker_nodes.append(TaskerNode("127.0.0.1", 1))

    testbase.assert_equal(controller.tasker_clients, [])
    return
