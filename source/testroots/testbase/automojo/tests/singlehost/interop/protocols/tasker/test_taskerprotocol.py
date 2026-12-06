"""
    Tests for the tasker protocol module: the protocol version check and the JSON payloads that replaced pickle
    between the controller and the nodes (MYT-022), and the mutual-TLS material (MYT-041).
"""

from datetime import datetime

import json

import ccai.testbase as testbase

from ccai.errors.exceptions import ConfigurationError

from ccai.testbase.results.model.progresscode import ProgressCode
from ccai.testbase.results.model.progressinfo import ProgressInfo
from ccai.testbase.results.model.progresstype import ProgressType
from ccai.testbase.results.model.resultcode import ResultCode
from ccai.testbase.results.model.taskingresult import TaskingResult

from ccai.interop.protocols.tasker.taskerexceptions import TaskerProtocolVersionError
from ccai.interop.protocols.tasker.taskerprotocol import (
    TASKER_PROTOCOL_VERSION,
    TaskerTlsMaterial,
    decode_tasking_events,
    decode_tasking_progress,
    decode_tasking_result,
    encode_json_value,
    encode_tasking_events,
    encode_tasking_progress,
    encode_tasking_result,
    verify_tasker_protocol_version,
)


def test_verify_tasker_protocol_version() -> None:
    verify_tasker_protocol_version(TASKER_PROTOCOL_VERSION, remote_role="tasker node", endpoint="1.2.3.4:8686")

    for version in (None, 1, TASKER_PROTOCOL_VERSION + 1):
        err = None
        try:
            verify_tasker_protocol_version(version, remote_role="tasker node", endpoint="1.2.3.4:8686")
        except TaskerProtocolVersionError as verr:
            err = verr

        testbase.assert_true(err is not None, f"protocol_version={version!r} is refused")
        testbase.assert_true("1.2.3.4:8686" in str(err), "the error names the endpoint")
        testbase.assert_true(isinstance(err, ConfigurationError), "a version mismatch is a configuration error")
    return


def test_progress_and_events_round_trip() -> None:
    progress = ProgressInfo("tid", ProgressType.NumericRange, "mod@Task", ProgressType.NumericRange, 0, 10, 5,
                            ProgressCode.Running, datetime.now(), {"step": "copy"})

    rebuilt = decode_tasking_progress(encode_tasking_progress(progress))
    testbase.assert_equal(rebuilt.id, "tid")
    testbase.assert_equal(rebuilt.status, ProgressCode.Running)
    testbase.assert_equal(rebuilt.when, progress.when)
    testbase.assert_equal(rebuilt.data, {"step": "copy"})

    testbase.assert_equal(encode_tasking_progress(None), None)
    testbase.assert_equal(decode_tasking_progress(None), None)

    events = decode_tasking_events(encode_tasking_events([{"tasking-id": "tid", "event-name": "ready", "payload": {"a": 1}}]))
    testbase.assert_equal([(ev.tasking_id, ev.event_name, ev.payload) for ev in events], [("tid", "ready", {"a": 1})])
    return


def test_cancelled_progress_and_result_round_trip() -> None:
    """
        MYT-358: the Cancelled progress code and a CANCELLED tasking result survive the JSON payloads, and the
        rebuilt result is still CANCELLED when it is finalized again.
    """
    progress = ProgressInfo("tid", ProgressType.NumericRange, "mod@Task", ProgressType.NumericRange, 0, 0, 0,
                            ProgressCode.Cancelled, datetime.now(), {})
    rebuilt_progress = decode_tasking_progress(encode_tasking_progress(progress))
    testbase.assert_equal(rebuilt_progress.status, ProgressCode.Cancelled)

    result = TaskingResult("tid", "mod@Task", "pid", "worker")
    result.mark_cancelled()
    result.finalize()

    for rebuilt in (decode_tasking_result(encode_tasking_result(result)),
                    decode_tasking_progress(encode_tasking_progress(result))):
        testbase.assert_true(isinstance(rebuilt, TaskingResult), "the result is rebuilt as a TaskingResult")
        testbase.assert_equal(rebuilt.result_code, ResultCode.CANCELLED)
        testbase.assert_equal(rebuilt.start, result.start)
        testbase.assert_equal(rebuilt.stop, result.stop)

        rebuilt.finalize()
        testbase.assert_equal(rebuilt.result_code, ResultCode.CANCELLED)
    return


def test_encode_json_value_rejects_non_json_values() -> None:
    testbase.assert_equal(json.loads(encode_json_value({"a": [1, 2]}, context="value")), {"a": [1, 2]})

    err = None
    try:
        encode_json_value({"a": object()}, context="keyword arguments of tasking method 'm'")
    except TypeError as terr:
        err = terr

    testbase.assert_true(err is not None and "tasking method 'm'" in str(err), "the error names the value")
    return


def test_tls_material_needs_all_three_files() -> None:
    testbase.assert_equal(TaskerTlsMaterial.create(certfile=None, keyfile=None, ca_certs=None, source="test"), None)

    material = TaskerTlsMaterial.create(certfile="c.crt", keyfile="c.key", ca_certs="ca.crt", source="test")
    testbase.assert_equal((material.certfile, material.keyfile, material.ca_certs), ("c.crt", "c.key", "ca.crt"))

    err = None
    try:
        TaskerTlsMaterial.create(certfile="c.crt", keyfile=None, ca_certs="ca.crt", source="test")
    except ConfigurationError as cerr:
        err = cerr
    testbase.assert_true(err is not None and "keyfile" in str(err), "the missing value is named")
    return
