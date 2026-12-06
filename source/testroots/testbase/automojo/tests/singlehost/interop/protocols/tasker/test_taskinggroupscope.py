import datetime
import ccai.testbase as testbase

from ccai.testbase.results.model.progressinfo import ProgressInfo
from ccai.testbase.results.model.progresscode import ProgressCode
from ccai.testbase.results.model.progresstype import ProgressType

from ccai.errors.exceptions import SemanticError
from ccai.interop.protocols.tasker.taskeraspects import TaskerAspects
from ccai.interop.protocols.tasker.taskercontroller import TaskerController
from ccai.interop.protocols.tasker.tasking import TaskingIdentity
from ccai.interop.protocols.tasker.taskinggroupscope import TaskingGroupScope


class DummyPromise:
    def __init__(self, tasking_id, fail_cancel=False):
        self.tasking_id = tasking_id
        self.cancel_called = False
        self.fail_cancel = fail_cancel

    def cancel(self):
        self.cancel_called = True
        if self.fail_cancel:
            raise RuntimeError("cancel failure")


class DummyRecorder:
    def __init__(self):
        self.records = []
        self.cleared = None
        self.posted = []
        self.summary_updates = 0

    def record(self, item):
        self.records.append(item)

    def clear_task_progress(self, ids):
        self.cleared = list(ids)

    def update_summary(self):
        self.summary_updates += 1

    def post_task_progress(self, progress_list):
        self.posted.append(progress_list)


class DummyAdapter:
    def __init__(self):
        self.checked = None

    def checkin_tasker_nodes(self, nodes):
        self.checked = list(nodes)


class DummyController:
    def __init__(self):
        self.wait_called = False
        self.promises_waited = None

    def execute_tasking_on_node_list(self, *args, **kwargs):
        return []

    def execute_tasking_on_node(self, *args, **kwargs):
        return None

    def wait_for_tasking_results(self, promises, aspects=None):
        self.wait_called = True
        self.promises_waited = list(promises)
        return ["result"]

    def wait_for_all_to_event(self, event_name, promises):
        return ["all"]

    def wait_for_any_to_event(self, event_name, promises):
        return ["any"]


def make_scope(promises=None):
    adapter = DummyAdapter()
    controller = DummyController()
    recorder = DummyRecorder()

    class TG:
        def __init__(self):
            self.inst_id = "gid"
            self.finalized = False

        def finalize(self):
            self.finalized = True

    tgroup = TG()
    nodes = ["n1", "n2"]
    aspects = None
    scope = TaskingGroupScope(
        name="scope",
        adapter=adapter,
        controller=controller,
        recorder=recorder,
        tgroup=tgroup,
        tnodes=nodes,
        aspects=aspects,
    )
    if promises:
        scope._promises = promises
    return scope, adapter, controller, recorder, tgroup


def test_cancel_tasks_collects_errors() -> None:
    prom1 = DummyPromise("p1")
    prom2 = DummyPromise("p2", fail_cancel=True)
    scope, _, _, _, _ = make_scope([prom1, prom2])
    err = None
    try:
        scope.cancel_tasks()
    except RuntimeError as exc:
        err = exc
    testbase.assert_equal(err is not None, True)
    testbase.assert_equal("p2" in str(err), True)
    testbase.assert_equal(prom1.cancel_called, True)
    testbase.assert_equal(prom2.cancel_called, True)
    return


def test_clear_summary_progress_calls_recorder() -> None:
    prom1 = DummyPromise("a")
    prom2 = DummyPromise("b")
    scope, _, _, recorder, _ = make_scope([prom1, prom2])
    scope._clear_summary_progress()
    testbase.assert_equal(recorder.cleared, ["a", "b"])
    testbase.assert_equal(recorder.summary_updates, 1)
    return


def test_notify_summary_progress_updates_recorder() -> None:
    scope, _, _, recorder, _ = make_scope([])
    pi = ProgressInfo(
        id="tid",
        category="cat",
        moniker="mon",
        ptype=ProgressType.Sequential,
        range_min="0",
        range_max="1",
        position="0",
        status=ProgressCode.Running,
        when=datetime.datetime.now(),
    )
    scope._notify_summary_progress([pi])
    testbase.assert_equal(scope._progress_reported, True)
    testbase.assert_equal(recorder.posted[0], [pi])
    testbase.assert_equal(recorder.summary_updates, 1)
    return


def test_update_group_records_results_once() -> None:
    scope, _, _, recorder, _ = make_scope([])
    scope._results = ["r1", "r2"]
    scope._update_group()
    scope._update_group()
    testbase.assert_equal(recorder.records, ["r1", "r2"])
    return


def test_finalize_sync_checks_in_nodes() -> None:
    prom = DummyPromise("tid")
    scope, adapter, controller, recorder, tgroup = make_scope([prom])
    scope._results = ["r1"]
    scope.finalize(sync=False)
    testbase.assert_equal(tgroup.finalized, True)
    testbase.assert_equal(recorder.records[-1], tgroup)
    testbase.assert_equal(adapter.checked, ["n1", "n2"])
    return


def test_scope_exit_keeps_the_original_error_and_checks_the_nodes_in() -> None:
    """
        MYT-738: a cancel failure in __exit__ does not replace the exception raised in the with-block, and the
        nodes are still checked back in.
    """
    scope, adapter, _, _, tgroup = make_scope([DummyPromise("tid", fail_cancel=True)])
    scope._results = []

    raised = None
    try:
        with scope:
            raise ValueError("original failure")
    except BaseException as err:
        raised = err

    testbase.assert_equal(type(raised).__name__, "ValueError")
    testbase.assert_equal(adapter.checked, ["n1", "n2"])
    testbase.assert_equal(tgroup.finalized, True)
    return


def test_finalize_checks_the_nodes_in_when_synchronize_fails() -> None:
    """
        MYT-738: the nodes are checked back in even when waiting for the results fails.
    """
    scope, adapter, controller, _, _ = make_scope([DummyPromise("tid")])

    def failing_wait(promises, aspects=None):
        raise TimeoutError("Timeout: Waiting for taskings to complete.")

    controller.wait_for_tasking_results = failing_wait

    raised = None
    try:
        scope.finalize()
    except TimeoutError as err:
        raised = err

    testbase.assert_true(raised is not None, "the synchronize error propagates")
    testbase.assert_equal(adapter.checked, ["n1", "n2"])
    return


class RecordingNode:
    def __init__(self):
        self.calls = []

    def execute_tasking(self, **kwargs):
        self.calls.append(kwargs)
        return object()


def _make_ncount_scope(nodes):
    scope = TaskingGroupScope("g", DummyAdapter(), TaskerController(), DummyRecorder(),
                              type("TG", (), {"inst_id": "gid", "finalize": lambda self: None})(), nodes,
                              TaskerAspects())
    return scope


def test_ncount_starts_that_many_taskings_on_every_node() -> None:
    """
        MYT-739: ncount starts that many taskings on every node; it is not passed to the tasking as a keyword
        parameter.
    """
    node_a = RecordingNode()
    node_b = RecordingNode()
    scope = _make_ncount_scope([node_a, node_b])

    promises = scope.execute_tasking(tasking=TaskingIdentity("m", "T"), ncount=3, extra=1)

    testbase.assert_equal(len(promises), 6)
    testbase.assert_equal(len(node_a.calls), 3)
    testbase.assert_equal(len(node_b.calls), 3)
    testbase.assert_equal(["ncount" in call for call in node_a.calls], [False, False, False])
    testbase.assert_equal(node_a.calls[0]["extra"], 1)
    testbase.assert_equal(len(scope.promises), 6)
    return


def test_ncount_on_a_single_node() -> None:
    """
        MYT-739: execute_tasking_on_node returns one promise for the default ncount=1 and a list for ncount > 1;
        an ncount below 1 is refused.
    """
    node = RecordingNode()
    scope = _make_ncount_scope([node])

    single = scope.execute_tasking_on_node(node, tasking=TaskingIdentity("m", "T"))
    several = scope.execute_tasking_on_node(node, tasking=TaskingIdentity("m", "T"), ncount=2)

    testbase.assert_equal(isinstance(single, list), False)
    testbase.assert_equal(len(several), 2)
    testbase.assert_equal(len(node.calls), 3)
    testbase.assert_equal(["ncount" in call for call in node.calls], [False, False, False])

    err = None
    try:
        scope.execute_tasking_on_node(node, tasking=TaskingIdentity("m", "T"), ncount=0)
    except SemanticError as serr:
        err = serr
    testbase.assert_true(err is not None, "ncount=0 is refused")
    return
