import json
import os
import time
from collections import OrderedDict
import tempfile
import ccai.testbase as testbase
from ccai.errors.exceptions import SemanticError
from ccai.interop.protocols.tasker.taskeraspects import TaskerAspects
from ccai.interop.protocols.tasker.taskerexceptions import TaskerProtocolVersionError
from ccai.interop.protocols.tasker.taskernode import TaskerNode
from ccai.interop.protocols.tasker.taskerprotocol import TASKER_PROTOCOL_VERSION
from ccai.interop.protocols.tasker.taskerserver import TaskerServer
from ccai.interop.protocols.tasker.taskerservice import TaskerService


def create_service(tmpdir: str) -> TaskerService:
    TaskerService.logging_directory = tmpdir
    TaskerService.active_sessions = OrderedDict()
    return TaskerService()


class DummySession:
    def __init__(self):
        self.shutdown_called = False

    def shutdown(self):
        self.shutdown_called = True
        return


def test_locked_get_session_validations() -> None:
    tmpdir = tempfile.mkdtemp()
    service = create_service(tmpdir)

    exc = None
    try:
        service._locked_get_session(None)  # type: ignore[arg-type]
    except ValueError as err:
        exc = err
    testbase.assert_equal(isinstance(exc, ValueError), True)

    exc = None
    try:
        service._locked_get_session("missing")
    except SemanticError as err:
        exc = err
    testbase.assert_equal(isinstance(exc, SemanticError), True)

    dummy_session = object()
    service.active_sessions["sess"] = dummy_session

    exc = None
    try:
        service._locked_get_session("bogus")
    except SemanticError as err:
        exc = err
    testbase.assert_equal(isinstance(exc, SemanticError), True)

    sess = service._locked_get_session("sess")
    testbase.assert_equal(sess is dummy_session, True)
    return


def test_archive_folder_creates_zip() -> None:
    tmpdir = tempfile.mkdtemp()
    service = create_service(tmpdir)

    src_dir = os.path.join(tmpdir, "src")
    os.makedirs(src_dir)
    with open(os.path.join(src_dir, "file.txt"), "w", encoding="utf-8") as f:
        f.write("data")

    dest_dir = os.path.join(tmpdir, "dest")
    archive_path = service.exposed_archive_folder(
        folder_to_archive=src_dir,
        dest_folder=dest_dir,
        archive_name="archive"
    )

    testbase.assert_equal(os.path.isfile(archive_path), True)
    testbase.assert_equal(archive_path.endswith(".zip"), True)
    testbase.assert_equal(os.path.dirname(archive_path), dest_dir)
    return


def test_file_and_folder_exists() -> None:
    tmpdir = tempfile.mkdtemp()
    service = create_service(tmpdir)

    folder = os.path.join(tmpdir, "folder")
    os.makedirs(folder)
    fname = os.path.join(folder, "data.txt")
    with open(fname, "w", encoding="utf-8") as f:
        f.write("info")

    testbase.assert_equal(service.exposed_file_exists(filename=fname), True)
    testbase.assert_equal(service.exposed_file_exists(filename=fname + "x"), False)
    testbase.assert_equal(service.exposed_folder_exists(folder=folder), True)
    testbase.assert_equal(service.exposed_folder_exists(folder=folder + "x"), False)
    return


def test_session_close_all_returns_none_when_no_sessions() -> None:
    tmpdir = tempfile.mkdtemp()
    service = create_service(tmpdir)

    closed_session = service.exposed_session_close_all()

    testbase.assert_equal(closed_session is None, True)
    testbase.assert_equal(len(TaskerService.active_sessions), 0)
    return


def test_session_close_all_returns_last_closed_session() -> None:
    tmpdir = tempfile.mkdtemp()
    service = create_service(tmpdir)

    sess1 = DummySession()
    sess2 = DummySession()

    TaskerService.active_sessions["sess1"] = sess1
    TaskerService.active_sessions["sess2"] = sess2

    closed_session = service.exposed_session_close_all()

    testbase.assert_equal(closed_session, "sess2")
    testbase.assert_equal(len(TaskerService.active_sessions), 0)
    testbase.assert_equal(sess1.shutdown_called, True)
    testbase.assert_equal(sess2.shutdown_called, True)
    return


def test_get_protocol_version_reports_the_package_version() -> None:
    tmpdir = tempfile.mkdtemp()
    service = create_service(tmpdir)

    testbase.assert_equal(service.exposed_get_protocol_version(), TASKER_PROTOCOL_VERSION)
    return


def test_session_open_refuses_a_controller_with_another_protocol_version() -> None:
    """
        MYT-022: a controller of an older release (no protocol version) or another protocol version cannot
        open a session; the error says to upgrade in lockstep.
    """
    tmpdir = tempfile.mkdtemp()
    service = create_service(tmpdir)

    for version in (None, TASKER_PROTOCOL_VERSION + 1):
        err = None
        try:
            service.exposed_session_open(worker="w", wref="0", output_directory=tmpdir, protocol_version=version)
        except TaskerProtocolVersionError as verr:
            err = verr

        testbase.assert_true(err is not None, f"TaskerProtocolVersionError raised for protocol_version={version!r}")
        testbase.assert_true("lockstep" in str(err), "the error says to upgrade in lockstep")

    testbase.assert_equal(len(TaskerService.active_sessions), 0)
    return


class EchoTasking:
    def echo(self, *args, **kwargs):
        return {"args": list(args), "kwargs": kwargs}


class TaskingSession:
    def __init__(self):
        self.activity_marks = 0

    def mark_activity(self):
        self.activity_marks += 1

    def get_tasking(self, tasking_id):
        return EchoTasking()


def test_call_tasking_method_passes_json_and_marks_session_activity() -> None:
    """
        MYT-022: tasking method arguments and the return value travel as JSON.  MYT-355: the call counts as
        activity on the session.
    """
    tmpdir = tempfile.mkdtemp()
    service = create_service(tmpdir)

    session = TaskingSession()
    TaskerService.active_sessions["sess"] = session

    rtnval_json = service.exposed_call_tasking_method(session_id="sess", tasking_id="tid", method_name="echo",
                                                      args_json=json.dumps([1, "two"]),
                                                      kwargs_json=json.dumps({"k": [3]}))

    testbase.assert_equal(json.loads(rtnval_json), {"args": [1, "two"], "kwargs": {"k": [3]}})
    testbase.assert_equal(session.activity_marks, 1)
    return


def _open_session(node: TaskerNode, output_directory: str, aspects: TaskerAspects):
    rtnval = node.session_open(worker="w", wref="0", output_directory=output_directory, aspects=aspects)
    return rtnval


def test_abandoned_session_expires_after_its_idle_timeout() -> None:
    """
        MYT-355: a controller that dies without session_close does not lock the node: once its session has been
        idle for longer than its session_idle_timeout, the next controller can open a session.  An active
        session is not expired.  (Loopback server, ephemeral port.)
    """
    tmpdir = tempfile.mkdtemp()
    TaskerService.active_sessions = OrderedDict()
    server = TaskerServer(hostname="127.0.0.1", port=0, logging_directory=os.path.join(tmpdir, "logs"))
    server.start()
    try:
        ipaddr, port = server.get_service_endpoint()

        short_idle = TaskerAspects(session_idle_timeout=5.0)

        crashed_controller_node = TaskerNode(ipaddr, port)
        _open_session(crashed_controller_node, os.path.join(tmpdir, "out1"), short_idle)
        # The controller process "dies" without calling session_close.
        del crashed_controller_node

        busy_err = None
        try:
            _open_session(TaskerNode(ipaddr, port), os.path.join(tmpdir, "out2"), short_idle)
        except RuntimeError as rerr:
            busy_err = rerr

        time.sleep(6.0)

        next_controller_node = TaskerNode(ipaddr, port)
        session_id = _open_session(next_controller_node, os.path.join(tmpdir, "out3"), short_idle)
    finally:
        for session in list(TaskerService.active_sessions.values()):
            session.shutdown()
        TaskerService.active_sessions.clear()
        server.close()

    testbase.assert_true(busy_err is not None, "a session that is not idle yet still holds the node")
    testbase.assert_true(session_id is not None, "the next controller opened a session after the idle timeout")
    return


def test_session_close_all_recovers_a_node_with_an_abandoned_session() -> None:
    """
        MYT-355: TaskerNode.session_close_all, which ClientTaskerController.start_tasker_network calls before it
        opens its session, frees a node held by an abandoned session right away.  (Loopback server.)
    """
    tmpdir = tempfile.mkdtemp()
    TaskerService.active_sessions = OrderedDict()
    server = TaskerServer(hostname="127.0.0.1", port=0, logging_directory=os.path.join(tmpdir, "logs"))
    server.start()
    try:
        ipaddr, port = server.get_service_endpoint()

        _open_session(TaskerNode(ipaddr, port), os.path.join(tmpdir, "out1"), TaskerAspects())

        next_controller_node = TaskerNode(ipaddr, port)
        closed_id = next_controller_node.session_close_all()
        session_id = _open_session(next_controller_node, os.path.join(tmpdir, "out2"), TaskerAspects())
        next_controller_node.session_close()
    finally:
        for session in list(TaskerService.active_sessions.values()):
            session.shutdown()
        TaskerService.active_sessions.clear()
        server.close()

    testbase.assert_true(closed_id is not None, "the abandoned session was closed")
    testbase.assert_true(session_id is not None, "the next controller opened a session")
    return
