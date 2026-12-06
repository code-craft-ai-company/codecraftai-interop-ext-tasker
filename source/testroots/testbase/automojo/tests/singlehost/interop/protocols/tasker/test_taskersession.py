import http.client
import json
import logging
import queue
import tempfile
import threading

from datetime import datetime, timedelta
import ccai.testbase as testbase

from ccai.interop.protocols.tasker.taskersession import TaskerSession
from ccai.interop.protocols.tasker.taskeraspects import TaskerAspects
from ccai.testbase.results.model.progressinfo import ProgressInfo
from ccai.testbase.results.model.progresscode import ProgressCode
from ccai.testbase.results.model.progresstype import ProgressType
from ccai.testbase.results.model.taskingresult import TaskingResult
from ccai.testbase.results.model.resultcode import ResultCode
from ccai.errors.exceptions import SemanticError
from ccai.interop.protocols.tasker.tasking import EVENT_TOKEN_HEADER
from ccai.interop.protocols.tasker.taskerprotocol import (
    decode_tasking_events,
    decode_tasking_progress,
    decode_tasking_result,
)


class DummyLogger:
    def __init__(self) -> None:
        self.entries = []

    def error(self, msg: str) -> None:
        self.entries.append(("error", msg))

    def info(self, msg: str) -> None:
        self.entries.append(("info", msg))


class DummyService:
    logger = DummyLogger()

    @classmethod
    def log_error(cls, message: str) -> None:
        cls.logger.error(message)

    @classmethod
    def log_info(cls, message: str) -> None:
        cls.logger.info(message)


class DummyTasking:
    def __init__(self) -> None:
        self.shutdown_called = False

    def shutdown(self) -> None:
        self.shutdown_called = True
        return

def make_session() -> TaskerSession:
    aspects = TaskerAspects(inactivity_timeout=0.1)
    return TaskerSession(DummyService, "worker", "wref", "/tmp", 10, aspects=aspects)


def test_post_and_get_tasking_events() -> None:
    session = make_session()
    event = {"tasking-id": "tid", "info": "hi"}
    session.post_event(event)

    data = session.get_tasking_events("tid")

    # The events are returned as a JSON document (MYT-022).
    testbase.assert_equal(json.loads(data), [event])
    return


def test_get_tasking_progress_returns_progress() -> None:
    session = make_session()
    prog = ProgressInfo(
        "tid",
        "cat",
        "mon",
        ProgressType.Sequential,
        "0",
        "1",
        "0",
        ProgressCode.Running,
        datetime.now(),
    )
    session._progress_table["tid"] = prog

    data = session.get_tasking_progress("tid")
    progress = decode_tasking_progress(data)

    testbase.assert_equal(progress.id, "tid")
    testbase.assert_equal(progress.status, ProgressCode.Running)
    return


def test_cancel_tasking_invokes_shutdown_when_running() -> None:
    session = make_session()
    task = DummyTasking()
    session._taskings_table["tid"] = task
    session._status_table["tid"] = ProgressCode.Running

    session.cancel_tasking("tid")

    testbase.assert_equal(task.shutdown_called, True)
    return


def test_cancel_tasking_raises_unknown_tasking() -> None:
    session = make_session()
    exc = None
    try:
        session.cancel_tasking("missing")
    except RuntimeError as err:
        exc = err

    testbase.assert_equal(isinstance(exc, RuntimeError), True)
    return


def test_dispose_tasking_removes_and_shutdown() -> None:
    session = make_session()
    task = DummyTasking()
    session._taskings_table["tid"] = task

    session.dispose_tasking("tid")

    testbase.assert_equal(task.shutdown_called, True)
    testbase.assert_equal("tid" in session._taskings_table, False)
    return


def test_has_completed_and_result_ready_checks() -> None:
    session = make_session()
    result = TaskingResult("tid", "name", "parent", "worker", result_code=ResultCode.PASSED)
    session._status_table["tid"] = ProgressCode.Completed
    session._results_table["tid"] = result

    ready = session.has_completed_and_result_ready("tid")

    testbase.assert_equal(ready, True)
    return


def test_cancelled_tasking_is_completed_and_its_result_ready() -> None:
    """
        MYT-358: Cancelled is a terminal status, so a waiter sees the result of a cancelled tasking as ready
        and can fetch it.
    """
    session = make_session()
    result = TaskingResult("tid", "name", "parent", "worker")
    result.mark_cancelled()
    result.finalize()
    session._taskings_table["tid"] = DummyTasking()
    session._status_table["tid"] = ProgressCode.Cancelled
    session._results_table["tid"] = result

    testbase.assert_equal(session.has_completed_and_result_ready("tid"), True)

    rebuilt = decode_tasking_result(session.get_tasking_result("tid"))
    testbase.assert_equal(rebuilt.result_code, ResultCode.CANCELLED)
    return


def test_cancelled_tasking_is_not_cancelled_again() -> None:
    """
        MYT-358: a tasking that is already Cancelled is not shut down again by cancel_tasking.
    """
    session = make_session()
    tasking = DummyTasking()
    session._taskings_table["tid"] = tasking
    session._status_table["tid"] = ProgressCode.Cancelled

    session.cancel_tasking("tid")

    testbase.assert_equal(tasking.shutdown_called, False)
    return


class QueueTaskingManager:
    """
        A tasking manager whose queue is a local queue.
    """

    def __init__(self) -> None:
        self.shutdown_called = False

    def Queue(self):
        return queue.Queue()

    def shutdown(self) -> None:
        self.shutdown_called = True


class ScriptedTasking:
    """
        A tasking whose execute() puts scripted progress items on the progress queue.
    """

    def __init__(self, items) -> None:
        self._items = items

    def execute(self, progress_queue, kwparams) -> None:
        for item in self._items:
            progress_queue.put_nowait(item)


def test_dispatched_cancelled_result_sets_status_cancelled() -> None:
    """
        MYT-358: when a tasking finishes with a CANCELLED result, the session records the status Cancelled,
        not Completed.
    """
    session = make_session()
    progress = ProgressInfo("tid", ProgressType.NumericRange, "mod@Task", ProgressType.NumericRange, 0, 0, 0,
                            ProgressCode.Cancelled, datetime.now(), {})
    result = TaskingResult("tid", "mod@Task", "pid", "worker")
    result.mark_cancelled()
    result.finalize()

    session._dispatch_task(threading.Event(), QueueTaskingManager(), ScriptedTasking([progress, result]),
                           "Task", "tid", "tasking", "pid", "/dev/null", {}, TaskerAspects(inactivity_timeout=1))

    testbase.assert_equal(session.get_tasking_status("tid"), ProgressCode.Cancelled.value)
    testbase.assert_equal(session.has_completed_and_result_ready("tid"), True)
    return


def test_get_tasking_result_raises_when_not_complete() -> None:
    session = make_session()
    session._taskings_table["tid"] = DummyTasking()
    session._status_table["tid"] = ProgressCode.Running

    exc = None
    try:
        session.get_tasking_result("tid")
    except SemanticError as err:
        exc = err

    testbase.assert_equal(isinstance(exc, SemanticError), True)
    return


def test_get_tasking_result_round_trips_as_json() -> None:
    """
        MYT-022: the result of a finished tasking is returned as a JSON document the controller rebuilds into a
        TaskingResult, errors included.
    """
    session = make_session()
    result = TaskingResult("tid", "mod@Task", "parent", "worker", result_code=ResultCode.ERRORED)
    try:
        raise ValueError("boom")
    except ValueError as err:
        from ccai.errors.xtraceback import create_traceback_detail
        result.add_error(create_traceback_detail(err))
    result.add_warning(["careful"])
    result.finalize()

    session._taskings_table["tid"] = DummyTasking()
    session._status_table["tid"] = ProgressCode.Errored
    session._results_table["tid"] = result

    data = session.get_tasking_result("tid")
    testbase.assert_equal(isinstance(data, str), True)

    rebuilt = decode_tasking_result(data)
    testbase.assert_equal(rebuilt.inst_id, "tid")
    testbase.assert_equal(rebuilt.name, "mod@Task")
    testbase.assert_equal(rebuilt.result_code, ResultCode.ERRORED)
    testbase.assert_equal(rebuilt.errors[0].extype, "ValueError")
    testbase.assert_equal(rebuilt.errors[0].traces[0].origin.lineno, result.errors[0].traces[0].origin.lineno)
    testbase.assert_equal(rebuilt.warnings, [["careful"]])
    testbase.assert_equal(rebuilt.start, result.start)
    testbase.assert_equal(rebuilt.stop, result.stop)
    return


def test_get_tasking_progress_of_a_finished_tasking_is_its_result() -> None:
    """
        MYT-022: the last progress of a finished tasking is its TaskingResult, which the JSON document keeps.
    """
    session = make_session()
    result = TaskingResult("tid", "name", "parent", "worker", result_code=ResultCode.PASSED)
    session._progress_table["tid"] = result

    progress = decode_tasking_progress(session.get_tasking_progress("tid"))

    testbase.assert_equal(isinstance(progress, TaskingResult), True)
    testbase.assert_equal(progress.result_code, ResultCode.PASSED)
    testbase.assert_equal(decode_tasking_progress(session.get_tasking_progress("unknown")), None)
    return


class DeadProxyTasking:
    """
        Stands in for the TaskingManager proxy after _dispatch_task shut the manager down.
    """

    def shutdown(self):
        raise FileNotFoundError(2, "No such file or directory")


def test_dispose_completed_tasking_releases_its_state() -> None:
    """
        MYT-737: disposing of a completed tasking does not call its dead process and releases its results,
        status, progress and events.
    """
    session = make_session()
    session._taskings_table["tid"] = DeadProxyTasking()
    session._status_table["tid"] = ProgressCode.Completed
    session._results_table["tid"] = object()
    session._progress_table["tid"] = object()
    session._events_table["tid"] = []

    session.dispose_tasking("tid")

    for table in (session._taskings_table, session._results_table, session._status_table,
                  session._progress_table, session._events_table):
        testbase.assert_equal("tid" in table, False, "per-tasking state left behind after dispose")
    return


def test_dispose_running_tasking_shuts_it_down() -> None:
    """
        MYT-737: a tasking that may still be running is shut down when it is disposed of.
    """
    session = make_session()
    task = DummyTasking()
    session._taskings_table["tid"] = task
    session._status_table["tid"] = ProgressCode.Running

    session.dispose_tasking("tid")

    testbase.assert_equal(task.shutdown_called, True)
    testbase.assert_equal("tid" in session._status_table, False)
    return


class LoggingServiceClass:
    logger = logging.getLogger("tasker-session-test")


def _create_session_with_event_server() -> TaskerSession:
    session = TaskerSession(LoggingServiceClass, "w", "0", output_directory=tempfile.mkdtemp(), log_level=logging.DEBUG)
    session.start_event_server()
    return session


def _post_event(endpoint, headers: dict, body: dict) -> int:
    host, port = endpoint
    conn = http.client.HTTPConnection(host, port, timeout=5)
    try:
        conn.request("POST", "/", body=json.dumps(body), headers=headers)
        resp = conn.getresponse()
        status = resp.status
    finally:
        conn.close()
    return status


def test_session_shutdown_closes_the_event_socket() -> None:
    """
        MYT-737: shutting a session down also closes the event server's listening socket.
    """
    session = _create_session_with_event_server()
    server = session._events_server

    session.shutdown()

    testbase.assert_equal(server.socket.fileno(), -1, "event server socket still open after session shutdown")
    return


def test_event_endpoint_requires_the_session_token() -> None:
    """
        MYT-683: an event posted without the session's event token is refused with 401 and not recorded; with
        the token it is accepted.
    """
    session = _create_session_with_event_server()
    try:
        event = {"tasking-id": "t1", "event-name": "ready", "payload": None}

        status_forged = _post_event(session._events_endpoint, {"Content-Type": "application/json"}, event)
        status_wrong = _post_event(session._events_endpoint, {"Content-Type": "application/json",
                                                              EVENT_TOKEN_HEADER: "not-the-token"}, event)
        recorded_before = decode_tasking_events(session.get_tasking_events("t1"))

        status_ok = _post_event(session._events_endpoint, {"Content-Type": "application/json",
                                                           EVENT_TOKEN_HEADER: session.events_token}, event)
        recorded_after = decode_tasking_events(session.get_tasking_events("t1"))
    finally:
        session.shutdown()

    testbase.assert_equal(status_forged, 401)
    testbase.assert_equal(status_wrong, 401)
    testbase.assert_equal(recorded_before, [])
    testbase.assert_equal(status_ok, 202)
    testbase.assert_equal([ev.event_name for ev in recorded_after], ["ready"])
    return


def test_event_endpoint_answers_every_request() -> None:
    """
        MYT-683: a JSON content type with parameters is accepted, and other content types or malformed bodies
        get a 4xx answer instead of no answer at all.
    """
    session = _create_session_with_event_server()
    try:
        token = session.events_token
        event = {"tasking-id": "t1", "event-name": "ready", "payload": None}

        status_charset = _post_event(session._events_endpoint, {"Content-Type": "application/json; charset=utf-8",
                                                                EVENT_TOKEN_HEADER: token}, event)
        status_text = _post_event(session._events_endpoint, {"Content-Type": "text/plain",
                                                             EVENT_TOKEN_HEADER: token}, event)
        status_no_id = _post_event(session._events_endpoint, {"Content-Type": "application/json",
                                                              EVENT_TOKEN_HEADER: token}, {"event-name": "x"})
    finally:
        session.shutdown()

    testbase.assert_equal(status_charset, 202)
    testbase.assert_equal(status_text, 415)
    testbase.assert_equal(status_no_id, 400)
    return


def test_session_idle_expiry_follows_its_aspects() -> None:
    """
        MYT-355: a session expires once it has been idle for longer than the session_idle_timeout of its aspects,
        every call restarts the idle time, and a session without an idle timeout never expires.
    """
    session = TaskerSession(DummyService, "worker", "wref", "/tmp", 10,
                            aspects=TaskerAspects(session_idle_timeout=60))
    now = datetime.now()

    testbase.assert_equal(session.is_idle_expired(now), False)
    testbase.assert_equal(session.is_idle_expired(now + timedelta(seconds=61)), True)

    session._last_activity = now - timedelta(seconds=120)
    session.mark_activity()
    testbase.assert_equal(session.is_idle_expired(), False)

    forever = TaskerSession(DummyService, "worker", "wref", "/tmp", 10,
                            aspects=TaskerAspects(session_idle_timeout=None))
    testbase.assert_equal(forever.is_idle_expired(now + timedelta(days=30)), False)
    return
