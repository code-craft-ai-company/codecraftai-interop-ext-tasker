import json
import logging
import threading

import os
import pickle
import shutil
import ssl
import subprocess
import tempfile

from datetime import datetime

import ccai.testbase as testbase
from ccai.errors.exceptions import ConfigurationError, SkipError
from ccai.interop.protocols.tasker.taskerexceptions import TaskerProtocolVersionError
from ccai.interop.protocols.tasker.taskernode import TaskerNode
from ccai.interop.protocols.tasker.taskeraspects import TaskerAspects
from ccai.interop.protocols.tasker.taskerprotocol import TASKER_PROTOCOL_VERSION, encode_tasking_progress
import ccai.interop.protocols.tasker.taskernode as taskernode
from ccai.testbase.mocking import create_module_patch
from ccai.testbase.results.model.progresscode import ProgressCode
from ccai.testbase.results.model.progressdelivery import SummaryProgressDelivery
from ccai.testbase.results.model.progressinfo import ProgressInfo, ProgressType


class DummyRoot:
    def __init__(self):
        self.session_open_args = []
        self.session_close_args = []
        self.execute_tasking_args = []
        self.call_tasking_method_args = []

    def get_protocol_version(self):
        return TASKER_PROTOCOL_VERSION

    def session_open(self, **kwargs):
        self.session_open_args.append(kwargs)
        return "SID"

    def session_close(self, session_id=None):
        self.session_close_args.append(session_id)
        return

    def execute_tasking(self, **kwargs):
        self.execute_tasking_args.append(kwargs)
        return {
            "module_name": kwargs["module_name"],
            "tasking_id": "tid",
            "task_name": kwargs["tasking_name"],
            "log_dir": "/logs",
        }

    def call_tasking_method(self, **kwargs):
        args = json.loads(kwargs["args_json"])
        kwargs_val = json.loads(kwargs["kwargs_json"])
        self.call_tasking_method_args.append((kwargs["session_id"], kwargs["tasking_id"], kwargs["method_name"], args, kwargs_val))
        return json.dumps("RESP")

    def get_tasking_progress(self, **kwargs):
        return None


class DummyClient:
    def __init__(self, root):
        self.root = root
        self.closed = False

    def close(self):
        self.closed = True
        return


class DummyPromise:
    def __init__(self, *args):
        self.args = args
        return


def test_create_connection_uses_timeout_and_connects():
    dummy = DummyClient(DummyRoot())
    with create_module_patch(taskernode.rpyc, "connect") as mock_conn:
        mock_conn.configure(return_value=dummy)
        aspects = TaskerAspects(sync_request_timeout=5)
        node = TaskerNode("1.1.1.1", 10, aspect=aspects)
        client = node._create_connection()

    testbase.assert_equal(client, dummy)
    testbase.assert_equal(mock_conn.call_count, 1)
    cargs, ckwargs = mock_conn.call_args
    testbase.assert_equal(cargs, ("1.1.1.1", 10))
    testbase.assert_equal(ckwargs["keepalive"], True)
    testbase.assert_equal(ckwargs["config"]["sync_request_timeout"], 5)
    testbase.assert_equal(node._protocol_config["sync_request_timeout"], 5)
    return


def test_session_open_sets_session_id_and_closes_client():
    root = DummyRoot()
    client = DummyClient(root)
    node = TaskerNode("1.2.3.4", 11)
    node._create_connection = lambda: client
    aspects = TaskerAspects(completion_timeout=5, session_idle_timeout=30)
    sid = node.session_open(worker="wk", wref=None, output_directory="out", log_level=logging.INFO, aspects=aspects)

    testbase.assert_equal(client.closed, True)
    testbase.assert_equal(sid, "SID")
    testbase.assert_equal(node.session_id, "SID")
    call = root.session_open_args[0]
    testbase.assert_equal(call["worker"], "wk")
    testbase.assert_equal(call["wref"], node.ipaddr)
    testbase.assert_equal(call["output_directory"], "out")
    testbase.assert_equal(call["log_level"], logging.INFO)
    # The aspects travel as a JSON document (MYT-022) and the controller announces its protocol version.
    testbase.assert_equal(json.loads(call["aspects"]), aspects.as_dict())
    testbase.assert_equal(call["protocol_version"], TASKER_PROTOCOL_VERSION)
    return


def test_session_close_resets_session_id_and_calls_remote():
    root = DummyRoot()
    client = DummyClient(root)
    node = TaskerNode("1.2.3.4", 11)
    node._session_id = "SID"
    node._create_connection = lambda: client

    node.session_close()

    testbase.assert_equal(client.closed, True)
    testbase.assert_equal(node.session_id, None)
    testbase.assert_equal(root.session_close_args, ["SID"])
    return


def test_execute_tasking_returns_promise():
    root = DummyRoot()
    client = DummyClient(root)
    node = TaskerNode("1.2.3.4", 11)
    node._session_id = "SID"
    node._create_connection = lambda: client
    with (
        create_module_patch(taskernode.rpyc, "BgServingThread") as mock_thread,
        create_module_patch(taskernode, "TaskingResultPromise") as mock_promise
    ):
        dummy_thread = object()
        mock_thread.configure(return_value=dummy_thread)
        captured = []
        captured_kwargs = []
        def promise_ctor(*args, **kwargs):
            captured.append(args)
            captured_kwargs.append(kwargs)
            return DummyPromise(*args)
        mock_promise.configure(side_effect=promise_ctor)

        prom = node.execute_tasking(module_name="mod", tasking_name="Task", param=1)

    testbase.assert_equal(isinstance(prom, DummyPromise), True)
    testbase.assert_equal(mock_thread.call_count, 1)
    testbase.assert_equal(len(root.execute_tasking_args), 1)
    call = root.execute_tasking_args[0]
    testbase.assert_equal(call["session_id"], "SID")
    testbase.assert_equal(call["worker"], node.ipaddr)
    testbase.assert_equal(call["module_name"], "mod")
    testbase.assert_equal(call["tasking_name"], "Task")
    testbase.assert_equal(call["param"], 1)
    testbase.assert_equal(captured[0][0], client)
    testbase.assert_equal(captured[0][1], dummy_thread)
    testbase.assert_equal(captured[0][2], "mod")
    testbase.assert_equal(captured[0][3], "tid")
    testbase.assert_equal(captured[0][4], "Task")
    testbase.assert_equal(captured[0][5], "/logs")
    testbase.assert_equal(captured[0][6], "SID")
    testbase.assert_equal(captured[0][7], node)
    # Without a summary progress delivery no progress monitor is attached to the promise.
    testbase.assert_equal(captured_kwargs[0], {"progress_monitor": None})
    testbase.assert_equal("summary_progress" in call, False)
    return


def test_call_tasking_method_passes_arguments_as_json():
    root = DummyRoot()
    client = DummyClient(root)
    node = TaskerNode("1.2.3.4", 11)
    node._session_id = "SID"
    node._create_connection = lambda: client

    result = node.call_tasking_method(tasking_id="tid", method_name="meth", args=[1, 2], kwargs={"k": 3})

    testbase.assert_equal(result, "RESP")
    testbase.assert_equal(client.closed, True)
    testbase.assert_equal(root.call_tasking_method_args, [("SID", "tid", "meth", [1, 2], {"k": 3})])
    return


class ProgressRoot(DummyRoot):
    """
        A tasker service root that reports a completed progress entry for every tasking.
    """

    def __init__(self, progress):
        super().__init__()
        self._progress = progress
        self.progress_requests = []
        return

    def get_tasking_progress(self, **kwargs):
        self.progress_requests.append(kwargs)
        return encode_tasking_progress(self._progress)


class DummyResponder:
    def __init__(self):
        self.stopped = False

    def stop(self):
        self.stopped = True
        return


def test_execute_tasking_delivers_summary_progress_to_the_callback():
    """
        The summary progress delivery resolved by execute_tasking (here the node default) is used: the
        returned promise gets a progress monitor that pulls the tasking progress and passes it to the
        delivery's callback, and the delivery itself is not sent to the remote tasker.
    """
    progress = ProgressInfo("tid", "cat", "mod@Task", ProgressType.NumericRange, 0, 10, 10,
                            ProgressCode.Completed, datetime.now(), {})
    root = ProgressRoot(progress)
    client = DummyClient(root)

    delivered = []
    callback_called = threading.Event()

    def progress_callback(progress_list):
        delivered.append(progress_list)
        callback_called.set()
        return

    summary = SummaryProgressDelivery(progress_interval=0.0, progress_callback=progress_callback)

    node = TaskerNode("1.2.3.4", 11, summary_progress=summary)
    node._session_id = "SID"
    node._create_connection = lambda: client

    with create_module_patch(taskernode.rpyc, "BgServingThread") as mock_thread:
        mock_thread.configure(return_value=DummyResponder())
        prom = node.execute_tasking(module_name="mod", tasking_name="Task")

    testbase.assert_equal(callback_called.wait(timeout=5), True)

    monitor = prom._progress_monitor
    testbase.assert_true(monitor is not None, "a progress monitor is attached to the promise")
    monitor._progress_thread.join(timeout=5)

    testbase.assert_equal(len(delivered), 1)
    testbase.assert_equal(delivered[0][0].id, "tid")
    testbase.assert_equal(delivered[0][0].status, ProgressCode.Completed)
    testbase.assert_equal(root.progress_requests[0], {"session_id": "SID", "tasking_id": "tid"})
    testbase.assert_equal("summary_progress" in root.execute_tasking_args[0], False)

    prom.close()
    return


class MarkerPayload:
    """
        Unpickling this creates a directory: stands in for code chosen by a malicious tasker node.
    """

    def __init__(self, marker: str):
        self.marker = marker
        return

    def __reduce__(self):
        return (os.mkdir, (self.marker,))


class MaliciousRoot:
    """
        A tasker service root that answers every query with a pickle.
    """

    def __init__(self, payload: bytes):
        self.payload = payload
        return

    def get_tasking_result(self, **kwargs):
        return self.payload

    def get_tasking_progress(self, **kwargs):
        return self.payload

    def get_tasking_events(self, **kwargs):
        return self.payload

    def call_tasking_method(self, **kwargs):
        return self.payload


def test_node_replies_are_never_unpickled():
    """
        MYT-022: the bytes a node returns for a result, progress, events or a tasking method call must not be
        unpickled by the controller (a malicious or impersonated node would run code in the controller).
    """
    marker = os.path.join(tempfile.mkdtemp(), "unpickled-by-controller")
    payload = pickle.dumps(MarkerPayload(marker))

    node = TaskerNode("127.0.0.1", 1)
    node._session_id = "SID"
    node._create_connection = lambda: DummyClient(MaliciousRoot(payload))

    queries = [
        lambda: node.get_tasking_result(tasking_id="t1"),
        lambda: node.get_tasking_progress(tasking_id="t1"),
        lambda: node.get_tasking_events(tasking_id="t1"),
        lambda: node.call_tasking_method(tasking_id="t1", method_name="m", args=[], kwargs={}),
    ]
    for query in queries:
        try:
            query()
        except Exception:
            # Rejecting the payload is fine, unpickling it is not.
            pass

    testbase.assert_equal(os.path.exists(marker), False, "a node reply was unpickled by the controller")
    return


def test_call_tasking_method_rejects_arguments_that_are_not_json():
    """
        MYT-022: tasking method arguments travel as JSON, other objects are refused before anything is sent.
    """
    root = DummyRoot()
    node = TaskerNode("1.2.3.4", 11)
    node._session_id = "SID"
    node._create_connection = lambda: DummyClient(root)

    err = None
    try:
        node.call_tasking_method(tasking_id="tid", method_name="meth", args=[object()], kwargs={})
    except TypeError as terr:
        err = terr

    testbase.assert_true(err is not None, "a TypeError is raised for an argument that is not JSON")
    testbase.assert_true("meth" in str(err), "the error names the tasking method")
    testbase.assert_equal(root.call_tasking_method_args, [])
    return


class OldVersionRoot(DummyRoot):
    """
        A tasker service root of a release that predates the protocol version handshake.
    """

    @property
    def get_protocol_version(self):
        raise AttributeError("'TaskerService' object has no attribute 'exposed_get_protocol_version'")


class OtherVersionRoot(DummyRoot):
    def get_protocol_version(self):
        return TASKER_PROTOCOL_VERSION + 1


def test_session_open_refuses_a_node_with_another_protocol_version():
    """
        MYT-022: controller and nodes are upgraded in lockstep; opening a session on a node that speaks another
        protocol version (or predates the handshake) fails with a clear TaskerProtocolVersionError and opens no
        session.
    """
    for root in (OldVersionRoot(), OtherVersionRoot()):
        client = DummyClient(root)
        node = TaskerNode("1.2.3.4", 11)
        node._create_connection = lambda: client

        err = None
        try:
            node.session_open(worker="wk", wref="0")
        except TaskerProtocolVersionError as verr:
            err = verr

        testbase.assert_true(err is not None, f"TaskerProtocolVersionError raised for {type(root).__name__}")
        testbase.assert_true("lockstep" in str(err) or "Upgrade" in str(err), "the error says how to fix it")
        testbase.assert_equal(root.session_open_args, [])
        testbase.assert_equal(client.closed, True)
        testbase.assert_equal(node.session_id, None)
    return


def test_session_close_all_closes_every_session_on_the_node():
    """
        MYT-355: TaskerNode.session_close_all asks the service to close all sessions, including sessions left
        behind by a controller that ended without closing its session.
    """
    class CloseAllRoot(DummyRoot):
        def __init__(self):
            super().__init__()
            self.close_all_calls = 0

        def session_close_all(self):
            self.close_all_calls += 1
            return "OLD-SID"

    root = CloseAllRoot()
    client = DummyClient(root)
    node = TaskerNode("1.2.3.4", 11)
    node._session_id = "SID"
    node._create_connection = lambda: client

    last = node.session_close_all()

    testbase.assert_equal(last, "OLD-SID")
    testbase.assert_equal(root.close_all_calls, 1)
    testbase.assert_equal(node.session_id, None)
    testbase.assert_equal(client.closed, True)
    return


def test_connection_does_not_change_the_shared_protocol_config():
    """
        MYT-354: a connection made with the default aspects (no request timeout) must not set the shared
        TASKER_PROTOCOL_CONFIG sync_request_timeout to None, and a node's own timeout stays on its own copy.
    """
    original_timeout = taskernode.TASKER_PROTOCOL_CONFIG["sync_request_timeout"]

    with create_module_patch(taskernode.rpyc, "connect") as mock_conn:
        mock_conn.configure(return_value=DummyClient(DummyRoot()))

        node = TaskerNode("127.0.0.1", 1)
        node._create_connection()
        default_kwargs = mock_conn.call_args[1]

        node_with_timeout = TaskerNode("127.0.0.1", 1, aspect=TaskerAspects(sync_request_timeout=7))
        node_with_timeout._create_connection()

    testbase.assert_equal(taskernode.TASKER_PROTOCOL_CONFIG["sync_request_timeout"], original_timeout)
    testbase.assert_equal(default_kwargs["config"]["sync_request_timeout"], original_timeout)
    testbase.assert_equal(node_with_timeout._protocol_config["sync_request_timeout"], 7)
    return


class FailingExecuteRoot(DummyRoot):
    def execute_tasking(self, **kwargs):
        raise ModuleNotFoundError("No module named 'no.such.module'")


def test_execute_tasking_releases_the_connection_when_the_remote_call_fails():
    """
        MYT-735: when the remote execute_tasking raises, the responder thread is stopped and the dedicated
        connection is closed before the error propagates.
    """
    client = DummyClient(FailingExecuteRoot())
    node = TaskerNode("127.0.0.1", 1)
    node._session_id = "SID"
    node._create_connection = lambda: client

    responder = DummyResponder()

    err = None
    with create_module_patch(taskernode.rpyc, "BgServingThread") as mock_thread:
        mock_thread.configure(return_value=responder)
        try:
            node.execute_tasking(module_name="no.such.module", tasking_name="X")
        except ModuleNotFoundError as merr:
            err = merr

    testbase.assert_true(err is not None, "the remote error propagates")
    testbase.assert_equal(responder.stopped, True)
    testbase.assert_equal(client.closed, True)
    return


def test_partial_tls_material_is_a_configuration_error():
    """
        MYT-041: mutual TLS needs the certificate, the key and the CA bundle; giving only some of them is a
        configuration error rather than a silent plain-text connection.
    """
    err = None
    try:
        TaskerNode("127.0.0.1", 1, certfile="/certs/controller.crt")
    except ConfigurationError as cerr:
        err = cerr

    testbase.assert_true(err is not None, "ConfigurationError raised for partial TLS material")
    testbase.assert_true("keyfile" in str(err) and "ca_certs" in str(err), "the error names the missing values")
    return


def test_tls_material_connects_with_ssl_and_requires_the_node_certificate():
    """
        MYT-041: with TLS material the node connects with rpyc.ssl_connect, presents its client certificate and
        requires a node certificate signed by the CA bundle.
    """
    node = TaskerNode("10.0.0.5", 8686, keyfile="/certs/c.key", certfile="/certs/c.crt", ca_certs="/certs/ca.crt")

    with create_module_patch(taskernode.rpyc, "ssl_connect") as mock_ssl:
        mock_ssl.configure(return_value=DummyClient(DummyRoot()))
        node._create_connection()

    cargs, ckwargs = mock_ssl.call_args
    testbase.assert_equal(cargs, ("10.0.0.5", 8686))
    testbase.assert_equal(ckwargs["keyfile"], "/certs/c.key")
    testbase.assert_equal(ckwargs["certfile"], "/certs/c.crt")
    testbase.assert_equal(ckwargs["ca_certs"], "/certs/ca.crt")
    testbase.assert_equal(ckwargs["cert_reqs"], ssl.CERT_REQUIRED)
    return


def _run_openssl(args, cwd):
    subprocess.run(["openssl"] + args, cwd=cwd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return


def _create_mtls_material(tmpdir: str):
    """
        Creates a throw-away CA plus a server and a client certificate for 127.0.0.1 with the openssl CLI.
    """
    _run_openssl(["req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", "ca.key", "-out", "ca.crt",
                  "-days", "1", "-subj", "/CN=tasker-test-ca"], tmpdir)
    for name in ("server", "client"):
        _run_openssl(["req", "-newkey", "rsa:2048", "-nodes", "-keyout", f"{name}.key", "-out", f"{name}.csr",
                      "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1"], tmpdir)
        _run_openssl(["x509", "-req", "-in", f"{name}.csr", "-CA", "ca.crt", "-CAkey", "ca.key", "-CAcreateserial",
                      "-out", f"{name}.crt", "-days", "1", "-copy_extensions", "copy"], tmpdir)
    return


def test_node_opens_a_session_on_a_mutual_tls_server():
    """
        MYT-041: TaskerServerDaemon only serves with SSLAuthenticator(cert_reqs=CERT_REQUIRED); a TaskerNode given
        the controller's TLS material opens a session on such a server (loopback, ephemeral port).
    """
    from rpyc.utils.authenticators import SSLAuthenticator
    from ccai.interop.protocols.tasker.taskerserver import TaskerServer
    from ccai.interop.protocols.tasker.taskerservice import TaskerService

    if shutil.which("openssl") is None:
        raise SkipError("The openssl CLI is needed to create the test certificates.")

    tmpdir = tempfile.mkdtemp()
    try:
        _create_mtls_material(tmpdir)
    except subprocess.CalledProcessError as cperr:
        raise SkipError(f"The openssl CLI could not create the test certificates: {cperr}") from cperr

    def tpath(name):
        return os.path.join(tmpdir, name)

    authenticator = SSLAuthenticator(tpath("server.key"), tpath("server.crt"), ca_certs=tpath("ca.crt"),
                                     cert_reqs=ssl.CERT_REQUIRED)
    server = TaskerServer(hostname="127.0.0.1", port=0, authenticator=authenticator,
                          logging_directory=os.path.join(tmpdir, "logs"))
    server.start()
    try:
        ipaddr, port = server.get_service_endpoint()

        plain_node = TaskerNode(ipaddr, port)
        plain_refused = False
        try:
            plain_node.session_open(worker="w", wref="0", output_directory=os.path.join(tmpdir, "plain"))
        except (EOFError, OSError):
            plain_refused = True

        node = TaskerNode(ipaddr, port, keyfile=tpath("client.key"), certfile=tpath("client.crt"),
                          ca_certs=tpath("ca.crt"))
        session_id = node.session_open(worker="w", wref="0", output_directory=os.path.join(tmpdir, "out"))
        node.session_close()
    finally:
        server.close()
        TaskerService.active_sessions.clear()

    testbase.assert_equal(plain_refused, True, "a connection without the client certificate is refused")
    testbase.assert_true(session_id is not None, "a session is opened over mutual TLS")
    return
