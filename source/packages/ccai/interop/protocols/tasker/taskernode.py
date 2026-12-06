"""
    .. module:: taskernode
    :platform: Darwin, Linux, Unix, Windows
    :synopsis: The :class:`TaskerNode` object used to interact with a remote tasker service.
    
    .. moduleauthor:: Myron Walker <myron.walker@gmail.com>
"""

__author__ = "Myron Walker"
__copyright__ = "Copyright 2025, Code Craft AI LLC"
__credits__ = []


from typing import Any, Dict, List, Optional, Union

import json
import logging
from ccai.xmodules.xlogging.enhancedloggers import getEnhancedLogger
import rpyc
import ssl
import weakref


from ccai.testbase.results.model.taskingresult import TaskingResult
from ccai.testbase.results.model.progressinfo import ProgressInfo
from ccai.testbase.results.model.progressdelivery import SummaryProgressDelivery

from ccai.interop.protocols.tasker.taskingresultpromise import TaskingResultPromise
from ccai.interop.protocols.tasker.taskingprogressmonitor import TaskingProgressMonitor
from ccai.interop.protocols.tasker.taskeraspects import (
    TaskerAspects,
    DEFAULT_TASKER_ASPECTS,
)
from ccai.interop.protocols.tasker.taskingevent import TaskingEvent
from ccai.interop.protocols.tasker.taskerexceptions import TaskerProtocolVersionError
from ccai.interop.protocols.tasker.taskerprotocol import (
    TASKER_PROTOCOL_VERSION,
    TaskerTlsMaterial,
    decode_json_value,
    decode_tasking_events,
    decode_tasking_progress,
    decode_tasking_result,
    encode_json_value,
    verify_tasker_protocol_version,
)

TASKER_PROTOCOL_CONFIG = {
    "allow_public_attrs": True,
    "allow_pickle": True,
    "import_custom_exceptions": True,
    "allow_custom_exceptions": True,
    "sync_request_timeout": 120,
    "logger": getEnhancedLogger(),
}


class TaskerNode:
    """
        The :class:`TaskerNode` object represents a remote tasker service endpoint.
    """

    def __init__(
        self,
        ipaddr: str,
        port: int,
        summary_progress: Optional[SummaryProgressDelivery] = None,
        protocol_config: Optional[Dict[str, Any]] = TASKER_PROTOCOL_CONFIG,
        aspect: TaskerAspects = DEFAULT_TASKER_ASPECTS,
        *,
        keyfile: Optional[str] = None,
        certfile: Optional[str] = None,
        ca_certs: Optional[str] = None,
    ):
        """
            Initializes a :class:`TaskerNode` that communicates with a tasker service.

            A tasker daemon only accepts mutual-TLS connections.  To reach one, pass the controller's client
            certificate, its private key and the CA bundle that signed the node certificates (for example from
            a landscape credential entry, see :meth:`TaskerTlsMaterial.from_credential`).  Without them the
            node connects without TLS, which only works for loopback servers such as the ones started by
            :class:`ProcessTaskerController`.

            :param ipaddr: IP address of the tasker service.
            :param port: Port number of the service.
            :param summary_progress: Optional summary progress delivery settings.
            :param protocol_config: Optional RPyC protocol configuration.  The node works on its own copy.
            :param aspect: Default tasker aspects for operations.
            :param keyfile: Path of the controller's PEM private key for mutual TLS.
            :param certfile: Path of the controller's PEM client certificate for mutual TLS.
            :param ca_certs: Path of the PEM CA bundle used to verify the tasker node's certificate.

            :raises ConfigurationError: When only some of the TLS values are given.
        """
        self._ipaddr = ipaddr
        self._port = port
        self._summary_progress = summary_progress
        self._aspects = aspect
        self._session_id = None

        # Each node works on its own copy so the per-node request timeout does not change the shared
        # module level configuration (MYT-354).
        if protocol_config is not None:
            protocol_config = dict(protocol_config)
        self._protocol_config = protocol_config

        self._tls_material = TaskerTlsMaterial.create(certfile=certfile, keyfile=keyfile, ca_certs=ca_certs,
                                                      source=f"the TaskerNode for {ipaddr}:{port}")
        return

    @property
    def ipaddr(self):
        """
            IP address of the tasker service.
        """
        return self._ipaddr

    @property
    def port(self):
        """
            Port number of the tasker service.
        """
        return self._port

    @property
    def session_id(self):
        """
            Current session identifier.
        """
        return self._session_id

    @property
    def tls_material(self) -> Optional[TaskerTlsMaterial]:
        """
            The TLS material used to connect to the tasker service, ``None`` when TLS is not used.
        """
        return self._tls_material

    def archive_folder(
        self,
        *,
        folder_to_archive: str,
        dest_folder: str,
        archive_name: str,
        compression_level: int = 7
    ) -> str:
        """
            Creates a compressed archive of a folder on the remote node.
            
            :param folder_to_archive: Folder path to archive.
            :param dest_folder: Destination folder for the archive.
            :param archive_name: Name of the created archive file.
            :param compression_level: Compression level for the archive.
            
            :returns: The full path to the remote archive file.
        """

        client = self._create_connection()

        try:
            rmt_archive_fullpath = client.root.archive_folder(
                folder_to_archive=folder_to_archive,
                dest_folder=dest_folder,
                archive_name=archive_name,
                compression_level=compression_level,
            )
        finally:
            client.close()

        return rmt_archive_fullpath

    def call_tasking_method(
        self,
        *,
        tasking_id: str,
        method_name: str,
        args: List[Any],
        kwargs: Dict[str, Any]
    ) -> Any:
        """
            Calls  the specified method on the remote tasking.
            
            :param tasking_id: The id of the tasking whose method you want to call.
            :param method_name: The name of the method to call on the tasking.
            :param args: A list of positiional arguements to pass to the remote method.
            :param kwargs: A dictionary of keyword arguements to pass to the remote method.

            The arguments and the return value travel as JSON, so they must only contain JSON types.

            :returns: Returns the response from the remote method.
        """
        args_json = encode_json_value(list(args), context=f"positional arguments of tasking method '{method_name}'")
        kwargs_json = encode_json_value(kwargs, context=f"keyword arguments of tasking method '{method_name}'")

        client = self._create_connection()

        try:
            rtnval_json = client.root.call_tasking_method(
                session_id=self._session_id,
                tasking_id=tasking_id,
                method_name=method_name,
                args_json=args_json,
                kwargs_json=kwargs_json,
            )
            rtnval = decode_json_value(str(rtnval_json))

        finally:
            client.close()

        return rtnval

    def cancel_tasking(self, *, tasking_id: str):
        """
            Cancel the specified tasking.
            
            :param tasking_id: The id of the tasking to cancel.
        """
        client = self._create_connection()

        try:
            client.root.cancel_tasking(
                session_id=self._session_id, tasking_id=tasking_id
            )
        finally:
            client.close()

        return

    def file_exists(self, *, filename: str) -> bool:
        """
            Determine if a file exists on the remote node.
            
            :param filename: Path to the remote file.
            
            :returns: ``True`` if the file exists.
        """

        client = self._create_connection()

        try:
            exists = client.root.file_exists(filename=filename)
        finally:
            client.close()

        return exists

    def folder_exists(self, *, folder: str) -> bool:
        """
            Determine if a folder exists on the remote node.
            
            :param folder: Path to the remote directory.
            
            :returns: ``True`` if the folder exists.
        """

        client = self._create_connection()

        try:
            exists = client.root.folder_exists(folder=folder)
        finally:
            client.close()

        return exists

    def get_tasking_events(self, *, tasking_id: str) -> List[dict]:
        """
            Retrieve any events that have been posted for the specified tasking.
            
            :param tasking_id: Identifier of the tasking whose events are requested.
            
            :returns: A list of event dictionaries.
        """

        client = self._create_connection()

        tevents = []
        try:
            tevents_json = client.root.get_tasking_events(
                session_id=self._session_id, tasking_id=tasking_id
            )
            tevents = decode_tasking_events(str(tevents_json))
        finally:
            client.close()

        return tevents

    def get_tasking_progress(self, *, tasking_id: str) -> Union[ProgressInfo, TaskingResult, None]:
        """
            Obtain progress information for a running tasking.
            
            :param tasking_id: Identifier of the tasking to query.
            
            :returns: A :class:`ProgressInfo` instance, the :class:`TaskingResult` of a finished tasking or
                      ``None`` if not available.
        """

        client = self._create_connection()

        tprog = None
        try:
            tprog_json = client.root.get_tasking_progress(
                session_id=self._session_id, tasking_id=tasking_id
            )
            if tprog_json is not None:
                tprog = decode_tasking_progress(str(tprog_json))
        finally:
            client.close()

        return tprog

    def get_tasking_status(self, *, tasking_id: str) -> str:
        """
            Retrieve the current status string for the given tasking.
            
            :param tasking_id: Identifier of the tasking to query.
            
            :returns: Status string reported by the tasker service.
        """

        client = self._create_connection()

        tstatus = None
        try:
            tstatus = client.root.get_tasking_status(
                session_id=self._session_id, tasking_id=tasking_id
            )
        finally:
            client.close()

        return tstatus

    def get_tasking_result(self, *, tasking_id: str) -> TaskingResult:
        """
            Fetch the final :class:`TaskingResult` for a completed tasking.
            
            :param tasking_id: Identifier of the tasking whose result is requested.
            
            :returns: The deserialized :class:`TaskingResult` instance.  A derived result type created by the
                      tasking is returned as a plain :class:`TaskingResult`.
        """

        client = self._create_connection()

        tresult = None
        try:
            tresult_json = client.root.get_tasking_result(
                session_id=self._session_id, tasking_id=tasking_id
            )
            tresult = decode_tasking_result(str(tresult_json))
        finally:
            client.close()

        return tresult

    def has_completed_and_result_ready(self, *, tasking_id: str) -> bool:
        """
            Check if a tasking has completed and the result is available.
            
            :param tasking_id: Identifier of the tasking to check.
            
            :returns: ``True`` if the task finished and the result can be fetched.
        """

        client = self._create_connection()

        try:
            complete_and_ready = client.root.has_completed_and_result_ready(
                session_id=self._session_id, tasking_id=tasking_id
            )
        finally:
            client.close()

        return complete_and_ready

    def execute_tasking(
        self,
        *,
        module_name: str,
        tasking_name: str,
        summary_progress: Optional[SummaryProgressDelivery] = None,
        aspects: Optional[TaskerAspects] = None,
        **kwargs
    ) -> TaskingResultPromise:
        """
            Execute a tasking on the remote node.

            Summary progress is pulled by the controller side: when a summary progress delivery is given (or
            the node was created with one), a :class:`TaskingProgressMonitor` is attached to the returned
            promise.  It polls the progress of the tasking every ``progress_interval`` seconds and passes it
            to ``progress_callback`` until the tasking completes or the promise is closed.  The delivery is
            not sent to the remote tasker because its callback runs locally.

            :param module_name: Name of the module containing the tasking.
            :param tasking_name: Name of the tasking class to execute.
            :param summary_progress: Optional summary progress delivery instance, defaults to the one the node
                                     was created with.
            :param aspects: Optional tasker aspects controlling execution.
            :param kwargs: Additional parameters passed to the tasking.

            :returns: A :class:`TaskingResultPromise` tracking the tasking.
        """

        # We are not going to automatically close this connection here, the promise owns it and closes it
        # when the promise is closed, because the remote end may use NetRef objects served over it.
        client = self._create_connection()

        responder = rpyc.BgServingThread(client)

        if aspects is None:
            aspects = self._aspects

        aspects_json = json.dumps(aspects.as_dict())

        if summary_progress is None:
            summary_progress = self._summary_progress

        try:
            taskref_info = client.root.execute_tasking(
                session_id=self._session_id,
                worker=self._ipaddr,
                module_name=module_name,
                tasking_name=tasking_name,
                aspects=aspects_json,
                **kwargs
            )

            progress_monitor = None
            if summary_progress is not None:
                progress_monitor = TaskingProgressMonitor(summary_progress, [])

            promise = TaskingResultPromise(
                client,
                responder,
                taskref_info["module_name"],
                taskref_info["tasking_id"],
                taskref_info["task_name"],
                taskref_info["log_dir"],
                self._session_id,
                self,
                progress_monitor=progress_monitor,
            )
        except BaseException:
            # No promise owns the connection, release it before the error propagates (MYT-735).
            try:
                responder.stop()
            finally:
                client.close()
            raise

        if progress_monitor is not None:
            progress_monitor.add_promise(promise)
            progress_monitor.start()

        return promise

    def session_close_all(self) -> Optional[str]:
        """
            Close every session that is open on the node, including sessions left behind by a controller that
            ended without closing its session.  Used before opening a session on a node this controller
            takes over.

            :returns: The identifier of the last session closed, or ``None`` when no session was open.
        """

        client = self._create_connection()

        try:
            last_session_id = client.root.session_close_all()
            self._session_id = None
        finally:
            client.close()

        return last_session_id

    def session_close(self):
        """
            Close the currently open tasking session on the node.
        """

        client = self._create_connection()

        try:
            client.root.session_close(session_id=self._session_id)
            self._session_id = None
        finally:
            client.close()

        return

    def session_open(
        self,
        *,
        worker: str,
        wref: str,
        output_directory: Optional[str] = None,
        log_level: Optional[int] = logging.DEBUG,
        aspects: Optional[TaskerAspects] = None
    ) -> str:
        """
            Open a new tasking session on the node.
            
            :param worker: Worker name for identification.
            :param wref: Worker reference value.
            :param output_directory: Directory for task outputs.
            :param log_level: Logging level for the remote tasker.
            :param aspects: Tasker aspects controlling session defaults, including the idle time after
                            which the node may expire the session.

            :returns: The session identifier string.

            :raises TaskerProtocolVersionError: When the node runs a release with a different tasker protocol
                                                version.
        """

        if aspects is None:
            aspects = self._aspects

        aspects_json = json.dumps(aspects.as_dict())

        client = self._create_connection()

        if wref is None:
            wref = self.ipaddr

        try:
            self._verify_protocol_version(client)

            session_id = client.root.session_open(
                worker=worker,
                wref=wref,
                output_directory=output_directory,
                log_level=log_level,
                aspects=aspects_json,
                protocol_version=TASKER_PROTOCOL_VERSION,
            )
            self._session_id = session_id
        finally:
            client.close()

        return self._session_id

    def reinitialize_logging(
        self,
        *,
        logging_directory: Optional[str] = None,
        logging_level: Optional[int] = None
    ):
        """
            Request the remote tasker service reinitialize its logging.
            
            :param logging_directory: Directory to place logs.
            :param logging_level: Logging level to set.
        """

        client = self._create_connection()

        try:
            client.root.reinitialize_logging(
                logging_directory=logging_directory, logging_level=logging_level
            )
        finally:
            client.close()

        return

    def resolve_path(self, *, path) -> str:
        """
            Resolve a path on the remote node returning the absolute path.
            
            :param path: Path to resolve.
            
            :returns: The resolved absolute path string.
        """

        client = self._create_connection()

        try:
            full_path = client.root.resolve_path(path=path)
        finally:
            client.close()

        return full_path

    def _create_connection(self):
        """
            Create and return an RPyC connection using the configured aspects.  When the node was given TLS
            material the connection uses mutual TLS and verifies the node certificate against the CA bundle.
        """

        protocol_config = self._protocol_config
        if self._aspects is not None and self._aspects.sync_request_timeout is not None:
            if protocol_config is None:
                protocol_config = {}
                self._protocol_config = protocol_config
            protocol_config["sync_request_timeout"] = self._aspects.sync_request_timeout

        if protocol_config is None:
            protocol_config = {}

        if self._tls_material is not None:
            client = rpyc.ssl_connect(
                self._ipaddr, self._port, keyfile=self._tls_material.keyfile, certfile=self._tls_material.certfile,
                ca_certs=self._tls_material.ca_certs, cert_reqs=ssl.CERT_REQUIRED, keepalive=True,
                config=protocol_config
            )
        else:
            client = rpyc.connect(
                self._ipaddr, self._port, keepalive=True, config=protocol_config
            )

        return client

    def _verify_protocol_version(self, client: Any):
        """
            Checks that the tasker service speaks the protocol version of this package.

            :param client: The connection to the tasker service.

            :raises TaskerProtocolVersionError: When the versions differ or the service is too old to report
                                                its version.
        """

        endpoint = f"{self._ipaddr}:{self._port}"

        try:
            remote_version = client.root.get_protocol_version()
        except AttributeError as aerr:
            errmsg = (f"The tasker node at {endpoint} does not report a tasker protocol version; it runs a release "
                      f"older than protocol version {TASKER_PROTOCOL_VERSION}. Upgrade the tasker service on the "
                      f"node to the controller's codecraftai-interop-ext-tasker release.")
            raise TaskerProtocolVersionError(errmsg) from aerr

        verify_tasker_protocol_version(remote_version, remote_role="tasker node", endpoint=endpoint)

        return


class TaskerClientNode(TaskerNode):
    """
        Represents a tasker node created from an existing network client.
    """

    def __init__(self, client: Any, ipaddr: str, port: int, *, keyfile: Optional[str] = None,
                 certfile: Optional[str] = None, ca_certs: Optional[str] = None):
        """
            Create a tasker node backed by an existing client connection.

            :param client: The landscape client that hosts the tasker service.
            :param ipaddr: IP address of the tasker service.
            :param port: Port number of the service.
            :param keyfile: Path of the controller's PEM private key for mutual TLS.
            :param certfile: Path of the controller's PEM client certificate for mutual TLS.
            :param ca_certs: Path of the PEM CA bundle used to verify the tasker node's certificate.
        """
        self._client_ref = weakref.ref(client)
        super().__init__(ipaddr, port, keyfile=keyfile, certfile=certfile, ca_certs=ca_certs)
        return

    @property
    def client(self) -> Any:
        """
            Return the client object backing this node.

            :returns: The client object used for communication.
        """
        return self._client_ref()
