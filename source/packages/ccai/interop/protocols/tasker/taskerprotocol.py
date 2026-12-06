"""
    .. module:: taskerprotocol
    :platform: Darwin, Linux, Unix, Windows
    :synopsis: Module containing the version and the JSON payload formats of the protocol spoken between a
    :class:`TaskerNode` (controller side) and a :class:`TaskerService` (node side), and the TLS material a
    controller uses to reach a node that requires mutual TLS.

    .. moduleauthor:: Myron Walker <myron.walker@gmail.com>
"""

__author__ = "Myron Walker"
__copyright__ = "Copyright 2025, Code Craft AI LLC"
__credits__ = []


from typing import Any, Dict, List, Optional, Union

import json
import os

from dataclasses import dataclass

from ccai.errors.exceptions import ConfigurationError
from ccai.errors.xtraceback import OriginDetail, TraceDetail, TracebackDetail

from ccai.testbase.results.model.progressinfo import ProgressInfo
from ccai.testbase.results.model.resultcode import ResultCode
from ccai.testbase.results.model.taskingresult import TaskingResult

from ccai.xmodules.xdatetime import parse_datetime

from ccai.interop.protocols.tasker.taskerexceptions import TaskerProtocolVersionError
from ccai.interop.protocols.tasker.taskingevent import TaskingEvent


# Version 1 exchanged pickled objects.  Version 2 exchanges JSON documents only, so a node cannot make the
# controller run code by returning a crafted payload.  The controller and the nodes are upgraded in lockstep;
# a mismatch is detected when a session is opened and fails with a :class:`TaskerProtocolVersionError`.
TASKER_PROTOCOL_VERSION = 2

PAYLOAD_KIND_PROGRESS = "progress"
PAYLOAD_KIND_TASKING_RESULT = "tasking-result"


def verify_tasker_protocol_version(remote_version: Any, *, remote_role: str, endpoint: str):
    """
        Verifies that the tasker protocol version reported by the other end matches this package.

        :param remote_version: The protocol version reported by the other end, ``None`` when it reported none
                               (a release older than protocol version 2).
        :param remote_role: Describes the other end in the error message, for example 'tasker node'.
        :param endpoint: Describes where the other end is, for the error message.

        :raises TaskerProtocolVersionError: When the versions differ.
    """

    if remote_version != TASKER_PROTOCOL_VERSION:
        reported = "no protocol version (a release older than protocol version 2)" if remote_version is None \
            else f"protocol version {remote_version!r}"

        errmsg_lines = [
            f"The {remote_role} at {endpoint} speaks {reported}, this side speaks tasker protocol version "
            f"{TASKER_PROTOCOL_VERSION}.",
            "The tasker controller and the tasker nodes must run the same codecraftai-interop-ext-tasker release;",
            "upgrade them in lockstep (redeploy the tasker service on the nodes) and try again.",
        ]
        errmsg = os.linesep.join(errmsg_lines)
        raise TaskerProtocolVersionError(errmsg)

    return


def encode_json_value(value: Any, *, context: str) -> str:
    """
        Encodes a value that must be passed as JSON (tasking method arguments and return values).

        :param value: The value to encode.
        :param context: Describes the value for the error message.

        :returns: The JSON document.

        :raises TypeError: When the value contains something that JSON cannot represent.
    """

    try:
        rtnval = json.dumps(value)
    except TypeError as terr:
        errmsg = f"The {context} must only contain JSON types (dict, list, str, int, float, bool, None). {terr}"
        raise TypeError(errmsg) from terr

    return rtnval


def decode_json_value(data: str) -> Any:
    """
        Decodes a JSON document created by :func:`encode_json_value`.

        :param data: The JSON document.

        :returns: The decoded value.
    """
    rtnval = json.loads(data)
    return rtnval


def encode_tasking_events(events: List[Dict[str, Any]]) -> str:
    """
        Encodes the event dictionaries posted by a tasking.

        :param events: The list of event dictionaries.

        :returns: The JSON document.
    """
    rtnval = json.dumps(events, default=str)
    return rtnval


def decode_tasking_events(data: str) -> List[TaskingEvent]:
    """
        Decodes the events created by :func:`encode_tasking_events`.

        :param data: The JSON document.

        :returns: A list of :class:`TaskingEvent` objects.
    """

    event_dicts = json.loads(data)

    rtnval = [TaskingEvent.from_dict(edata) for edata in event_dicts]

    return rtnval


def encode_tasking_result(result: TaskingResult) -> str:
    """
        Encodes a :class:`TaskingResult`.  A derived result type is sent as its ``as_dict`` representation
        and decoded as a plain :class:`TaskingResult`.

        :param result: The tasking result.

        :returns: The JSON document.
    """
    rtnval = json.dumps(result.as_dict(), default=str)
    return rtnval


def decode_tasking_result(data: str) -> TaskingResult:
    """
        Decodes a tasking result created by :func:`encode_tasking_result`.

        :param data: The JSON document.

        :returns: The rebuilt :class:`TaskingResult`.
    """
    rtnval = tasking_result_from_dict(json.loads(data))
    return rtnval


def encode_tasking_progress(progress: Union[ProgressInfo, TaskingResult, None]) -> Optional[str]:
    """
        Encodes the last progress of a tasking.  A finished tasking reports its :class:`TaskingResult` as its
        last progress, so the document carries the kind of payload.

        :param progress: The progress, the result of a finished tasking or ``None``.

        :returns: The JSON document or ``None`` when there is no progress.
    """

    rtnval = None

    if isinstance(progress, TaskingResult):
        rtnval = json.dumps({"kind": PAYLOAD_KIND_TASKING_RESULT, "data": progress.as_dict()}, default=str)
    elif progress is not None:
        rtnval = json.dumps({"kind": PAYLOAD_KIND_PROGRESS, "data": progress.as_dict()}, default=str)

    return rtnval


def decode_tasking_progress(data: Optional[str]) -> Union[ProgressInfo, TaskingResult, None]:
    """
        Decodes the progress created by :func:`encode_tasking_progress`.

        :param data: The JSON document or ``None``.

        :returns: A :class:`ProgressInfo`, a :class:`TaskingResult` or ``None``.
    """

    rtnval = None

    if data is not None:
        document = json.loads(data)

        kind = document["kind"]
        if kind == PAYLOAD_KIND_TASKING_RESULT:
            rtnval = tasking_result_from_dict(document["data"])
        elif kind == PAYLOAD_KIND_PROGRESS:
            rtnval = ProgressInfo.from_dict(document["data"])
        else:
            errmsg = f"Unknown tasking progress payload kind={kind!r}."
            raise ValueError(errmsg)

    return rtnval


def traceback_detail_from_dict(data: Dict[str, Any]) -> TracebackDetail:
    """
        Rebuilds a :class:`TracebackDetail` from its dataclass dictionary.

        :param data: The dictionary created by ``dataclasses.asdict``.

        :returns: The rebuilt :class:`TracebackDetail`.
    """

    traces = []
    for tdata in data.get("traces", []):
        origin_data = tdata["origin"]
        origin = OriginDetail(origin_data["file"], origin_data["lineno"], origin_data["scope"])
        trace = TraceDetail(origin, tdata["call"], tdata["code"], tdata.get("context"))
        traces.append(trace)

    rtnval = TracebackDetail(data["extype"], data["exargs"], traces)

    return rtnval


def tasking_result_from_dict(data: Dict[str, Any]) -> TaskingResult:
    """
        Rebuilds a :class:`TaskingResult` from the dictionary created by :meth:`TaskingResult.as_dict`.

        :param data: The result dictionary.

        :returns: The rebuilt :class:`TaskingResult`.
    """

    tresult = TaskingResult(data["instance"], data["name"], data["parent"], data["worker"],
                            result_code=ResultCode[data["result"]], prefix=data["prefix"])

    # TaskingResult offers no setters for its start and stop times.
    tresult._start = parse_datetime(data["start"])
    if data.get("stop"):
        tresult._stop = parse_datetime(data["stop"])

    tresult.add_return_value(data.get("rvalue"))

    detail = data.get("detail", {})

    for edata in detail.get("errors", []):
        tresult.add_error(traceback_detail_from_dict(edata))

    for fdata in detail.get("failures", []):
        tresult.add_failure(traceback_detail_from_dict(fdata))

    for warn_lines in detail.get("warnings", []):
        tresult.add_warning(warn_lines)

    if "documentation" in detail:
        tresult.set_documentation(detail["documentation"])

    return tresult


@dataclass(frozen=True)
class TaskerTlsMaterial:
    """
        The certificate, private key and CA bundle used for mutual TLS between a tasker controller and the
        tasker nodes.  The files are supplied by the operator; the tasker package never creates a CA.
    """

    certfile: str
    keyfile: str
    ca_certs: str

    @classmethod
    def create(cls, *, certfile: Optional[str], keyfile: Optional[str], ca_certs: Optional[str],
               source: str) -> Optional["TaskerTlsMaterial"]:
        """
            Creates the TLS material from its three file paths.

            :param certfile: Path of the PEM certificate.
            :param keyfile: Path of the PEM private key.
            :param ca_certs: Path of the PEM CA bundle used to verify the other end.
            :param source: Describes where the values came from, for the error message.

            :returns: The TLS material, or ``None`` when none of the three values is given.

            :raises ConfigurationError: When only some of the three values are given.
        """

        rtnval = None

        values = {"certfile": certfile, "keyfile": keyfile, "ca_certs": ca_certs}
        missing = [name for name, val in values.items() if val is None or len(str(val)) == 0]

        if len(missing) < len(values):
            if len(missing) > 0:
                errmsg = (f"Mutual TLS for the tasker needs 'certfile', 'keyfile' and 'ca_certs'; {source} is "
                          f"missing {missing}.")
                raise ConfigurationError(errmsg)

            rtnval = cls(certfile=str(certfile), keyfile=str(keyfile), ca_certs=str(ca_certs))

        return rtnval

    @classmethod
    def from_credential(cls, credential: Any) -> "TaskerTlsMaterial":
        """
            Creates the TLS material from a landscape credential entry that exposes ``certfile``, ``keyfile``
            and ``ca_certs`` attributes.

            :param credential: The credential object.

            :returns: The TLS material.

            :raises ConfigurationError: When the credential does not provide all three values.
        """

        identifier = getattr(credential, "identifier", repr(credential))
        source = f"the credential {identifier!r}"

        rtnval = cls.create(certfile=getattr(credential, "certfile", None),
                            keyfile=getattr(credential, "keyfile", None),
                            ca_certs=getattr(credential, "ca_certs", None), source=source)
        if rtnval is None:
            errmsg = f"Mutual TLS for the tasker needs 'certfile', 'keyfile' and 'ca_certs'; {source} has none of them."
            raise ConfigurationError(errmsg)

        return rtnval
