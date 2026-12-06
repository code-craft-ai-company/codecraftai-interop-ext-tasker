"""
    .. module:: taskercontroller
    :platform: Darwin, Linux, Unix, Windows
    :synopsis: The :class:`TaskerController` package contains the controller object used to create a distributed
    network of :class:`TaskerService` objects.
    
    .. moduleauthor:: Myron Walker <myron.walker@gmail.com>
"""

__author__ = "Myron Walker"
__copyright__ = "Copyright 2025, Code Craft AI LLC"
__credits__ = []


from typing import Any, List, Optional, Type, Union


import logging
import os
import time


from datetime import datetime, timedelta

from ccai.errors.exceptions import AbstractMethodError, SemanticError

from ccai.testbase.results.model.taskingresult import TaskingResult
from ccai.testbase.results.model.progressdelivery import SummaryProgressDelivery

from ccai.interop.interfaces.inetworkclient import INetworkClient
from ccai.interop.protocols.tasker.taskeraspects import (
    TaskerAspects,
    DEFAULT_TASKER_ASPECTS,
)
from ccai.interop.protocols.tasker.tasking import Tasking, TaskingIdentity
from ccai.interop.protocols.tasker.taskernode import TaskerNode, TaskerClientNode
from ccai.interop.protocols.tasker.taskingresultpromise import TaskingResultPromise
from ccai.interop.protocols.tasker.taskerservice import TaskerService
from ccai.interop.protocols.tasker.taskerservermanager import (
    TaskerServerManager,
    spawn_tasking_server_process,
)
from ccai.interop.protocols.tasker.taskingevent import TaskingEvent
from ccai.interop.protocols.tasker.taskerprotocol import TaskerTlsMaterial

from ccai.xmodules.xformatting import indent_lines_list

TASKER_PORT = 8686


class TaskerController:
    """
        The :class:`TaskerController` object lets you startup and control task processing across
        a collection of clients.
    """

    def __init__(
        self,
        logging_directory: Optional[str] = None,
        summary_progress: Optional[SummaryProgressDelivery] = None,
        aspects: Optional[TaskerAspects] = DEFAULT_TASKER_ASPECTS,
    ):
        """
            Initialize the :class:`TaskerController`.
            
            :param logging_directory: Directory where task logs are stored.
            :param summary_progress: Optional summary progress delivery settings.
            :param aspects: Default tasker aspects for operations.
        """
        self._logging_directory = logging_directory
        self._summary_progress = summary_progress
        self._aspects = aspects

        self._tasker_nodes: List[TaskerNode] = []
        self._network_started = False
        return

    @property
    def tasker_clients(self) -> List[INetworkClient]:
        """
            List of network clients associated with tasker nodes.  Nodes that are not backed by a network
            client (the local nodes of a :class:`ProcessTaskerController`) have no entry.

            :returns: A list of :class:`INetworkClient` objects.
        """
        clients = [tn.client for tn in self._tasker_nodes if isinstance(tn, TaskerClientNode)]
        return clients

    @property
    def tasker_nodes(self):
        """
            List of tasker nodes under management.

            :returns: List of :class:`TaskerNode` objects.
        """
        return self._tasker_nodes

    def execute_tasking_on_all_nodes(
        self,
        *,
        tasking: Union[TaskingIdentity, Type[Tasking]],
        parent_id: str = None,
        summary_progress: Optional[SummaryProgressDelivery] = None,
        aspects: Optional[TaskerAspects] = None,
        **kwargs,
    ) -> List[TaskingResultPromise]:
        """
            Execute a tasking on every node managed by this controller.
            
            :param tasking: Tasking identity or type to execute.
            :param parent_id: Optional parent task identifier.
            :param summary_progress: Optional summary progress handler.
            :param aspects: Aspects controlling tasking behavior.
            :param kwargs: Additional keyword arguments passed to the tasking.
            
            :returns: List of promises for each dispatched tasking.
        """

        if aspects is None:
            aspects = self._aspects

        promise_list = []

        if not isinstance(tasking, TaskingIdentity):
            tasking = tasking.get_identity()
        module_name, tasking_name = tasking.as_tuple()

        for node in self._tasker_nodes:
            promise = node.execute_tasking(
                module_name=module_name,
                tasking_name=tasking_name,
                parent_id=parent_id,
                summary_progress=summary_progress,
                aspects=aspects,
                **kwargs,
            )
            promise_list.append(promise)

        return promise_list

    def execute_tasking_on_node(
        self,
        node: TaskerNode,
        *,
        tasking: Union[TaskingIdentity, Type[Tasking]],
        parent_id: str = None,
        summary_progress: Optional[SummaryProgressDelivery] = None,
        aspects: Optional[TaskerAspects] = None,
        **kwargs,
    ) -> TaskingResultPromise:
        """
            Execute a tasking on a specific node.
            
            :param node: Node on which to run the tasking.
            :param tasking: Tasking identity or type to execute.
            :param parent_id: Optional parent task identifier.
            :param summary_progress: Optional summary progress handler.
            :param aspects: Aspects controlling tasking behavior.
            :param kwargs: Additional keyword arguments passed to the tasking.
            
            :returns: Promise for the dispatched tasking.
        """

        if aspects is None:
            aspects = self._aspects

        promise = None

        if not isinstance(tasking, TaskingIdentity):
            tasking = tasking.get_identity()
        module_name, tasking_name = tasking.as_tuple()

        promise = node.execute_tasking(
            module_name=module_name,
            tasking_name=tasking_name,
            parent_id=parent_id,
            summary_progress=summary_progress,
            aspects=aspects,
            **kwargs,
        )

        return promise

    def execute_tasking_on_node_list(
        self,
        node_list: List[TaskerNode],
        *,
        tasking: Union[TaskingIdentity, Type[Tasking]],
        parent_id: str = None,
        summary_progress: Optional[SummaryProgressDelivery] = None,
        aspects: Optional[TaskerAspects] = None,
        **kwargs,
    ) -> List[TaskingResultPromise]:
        """
            Execute a tasking on a list of nodes.
            
            :param node_list: List of nodes where the tasking will run.
            :param tasking: Tasking identity or type to execute.
            :param parent_id: Optional parent task identifier.
            :param summary_progress: Optional summary progress handler.
            :param aspects: Aspects controlling tasking behavior.
            :param kwargs: Additional keyword arguments passed to the tasking.
            
            :returns: List of promises for the dispatched taskings.
        """

        if aspects is None:
            aspects = self._aspects

        promise_list = []

        if not isinstance(tasking, TaskingIdentity):
            tasking = tasking.get_identity()
        module_name, tasking_name = tasking.as_tuple()

        for node in node_list:
            promise = node.execute_tasking(
                module_name=module_name,
                tasking_name=tasking_name,
                parent_id=parent_id,
                summary_progress=summary_progress,
                aspects=aspects,
                **kwargs,
            )
            promise_list.append(promise)

        return promise_list

    def reinitialize_logging_on_nodes(
        self,
        *,
        logging_directory: Optional[str] = None,
        logging_level: Optional[int] = None,
        taskings_log_directory: Optional[str] = None,
        taskings_log_level: Optional[int] = None,
    ):
        """
            Reconfigure the service logging of all tasker nodes.

            Tasking logs follow the output directory and log level of the session the tasking runs in, so the
            tasker service has no separate tasking log settings.  ``taskings_log_directory`` and
            ``taskings_log_level`` are kept for compatibility and are rejected when given.

            :param logging_directory: Directory for the tasker service logs on the nodes.
            :param logging_level: Logging level for the tasker service logs on the nodes.
            :param taskings_log_directory: Not supported, must be ``None``.
            :param taskings_log_level: Not supported, must be ``None``.

            :raises SemanticError: When ``taskings_log_directory`` or ``taskings_log_level`` is given.
        """

        if taskings_log_directory is not None or taskings_log_level is not None:
            errmsg_lines = [
                "The tasker service has no separate tasking log settings, 'taskings_log_directory' and",
                "'taskings_log_level' are not supported. Tasking logs follow the 'output_directory' and 'log_level'",
                "passed when the tasker network (the node sessions) is started.",
            ]
            errmsg = os.linesep.join(errmsg_lines)
            raise SemanticError(errmsg)

        for node in self._tasker_nodes:
            node.reinitialize_logging(
                logging_directory=logging_directory,
                logging_level=logging_level,
            )

        return

    def start_tasker_network(
        self,
        clients: Optional[List[INetworkClient]] = None,
        output_directory: Optional[str] = None,
        log_level: Optional[int] = logging.DEBUG,
    ):
        """
            Starts the tasker network.  Must be implemented by subclasses.

            The parameters describe the common shape of the overrides so a caller holding a
            :class:`TaskerController` reference can start any controller.  Controllers that build
            their network from existing clients (:class:`ClientTaskerController`) require ``clients``;
            controllers that spawn their own nodes (:class:`ProcessTaskerController`) take a node
            count in its place.

            :param clients: The network clients to start tasker nodes on, for controllers that use
                            existing clients.
            :param output_directory: Optional directory for task outputs.
            :param log_level: Logging level for the tasker servers.

            :raises: AbstractMethodError
        """
        raise AbstractMethodError("The 'start_tasker_network' method must be overloaded.")

    def stop_tasker_network(self):
        """
            Stop the tasker network. Must be implemented by subclasses.
        """

        raise AbstractMethodError(
            "The 'stop_tasker_network' method must be overloaded."
        )

    def wait_for_all_to_event(
        self,
        event_name: str,
        promises: List[TaskingResultPromise],
        aspects: Optional[TaskerAspects] = None,
    ) -> List[TaskingEvent]:
        """
            This is a special wait function that checks all tasks in a list of promises to see if they
            are complete, without blocking on a single task.  It also can poll for progress and report
            progress of the tasks if a summary_progress parameter is provided.

            :returns: A list of :class:`TaskingEvent` objects that fired the specified event.
        """

        if aspects is None:
            aspects = self._aspects

        # We should always have a completion_timeout and completion_interval, if we don't
        # something is wrong
        timeout = aspects.completion_timeout
        interval = aspects.completion_interval

        now_time = datetime.now()
        start_time = now_time
        end_time = start_time + timedelta(seconds=timeout)

        wait_on = [np for np in promises]
        not_ready = []

        while True:
            events_found = []

            # Loop through our promises and check the status of the results
            while len(wait_on) > 0:
                np = wait_on.pop()
                events = np.get_events()

                has_fired = False
                ev: TaskingEvent
                for ev in events:
                    if ev.event_name == event_name:
                        events_found.append(ev)
                        has_fired = True
                        break

                if not has_fired:
                    # A finished tasking will never fire the event, stop waiting for it (MYT-351).
                    if np.is_task_complete():
                        self._raise_completed_without_event(np, event_name)

                    not_ready.append(np)

            if len(not_ready) == 0:
                # We are done, every tasking has fired the specified event
                break
            else:
                # Reset our wait lists so we can circle back
                # after a short word from our sponsers, even
                # though some of promises may have completed
                # we still want to visit them because it will
                # update the last session activity on the tasker
                # server
                wait_on = [p for p in promises]
                not_ready = []

            now_time = datetime.now()
            if now_time > end_time:
                err_msg_lines = [
                    f"Timeout: Waiting for taskings to fire event='{event_name}'."
                ]
                errmsg = os.linesep.join(err_msg_lines)
                raise TimeoutError(errmsg)

            time.sleep(interval)

        return events_found

    def wait_for_any_to_event(
        self,
        event_name: str,
        promises: List[TaskingResultPromise],
        aspects: Optional[TaskerAspects] = None,
    ) -> List[TaskingEvent]:
        """
            This is a special wait function that checks all tasks in a list of promises to see if they
            are complete, without blocking on a single task.  It also can poll for progress and report
            progress of the tasks if a summary_progress parameter is provided.

            :returns: A list of :class:`TaskingEvent` objects from tasks that fired the specified event.
        """

        if aspects is None:
            aspects = self._aspects

        # We should always have a completion_timeout and completion_interval, if we don't
        # something is wrong
        timeout = aspects.completion_timeout
        interval = aspects.completion_interval

        now_time = datetime.now()
        start_time = now_time
        end_time = start_time + timedelta(seconds=timeout)

        wait_on = [np for np in promises]
        ready = []

        while True:
            events_found = []

            # Loop through our promises and check the status of the results
            while len(wait_on) > 0:
                np = wait_on.pop()

                events = np.get_events()

                has_fired = False
                ev: TaskingEvent
                for ev in events:
                    if ev.event_name == event_name:
                        events_found.append(ev)
                        ready.append(np)
                        has_fired = True
                        break

                # A finished tasking that has not fired the event never will (MYT-351).
                if not has_fired and np.is_task_complete():
                    self._raise_completed_without_event(np, event_name)

            if len(ready) > 0:
                # We are done, we are only waiting for any node to report
                break
            else:
                # Reset our wait lists so we can circle back
                # after a short word from our sponsers, even
                # though some of promises may have completed
                # we still want to visit them because it will
                # update the last session activity on the tasker
                # server
                wait_on = [p for p in promises]

            now_time = datetime.now()
            if now_time > end_time:
                err_msg_lines = [
                    f"Timeout: Waiting for taskings to fire event='{event_name}'."
                ]
                errmsg = os.linesep.join(err_msg_lines)
                raise TimeoutError(errmsg)

            time.sleep(interval)

        return events_found

    def wait_for_tasking_results(
        self,
        promises: List[TaskingResultPromise],
        aspects: Optional[TaskerAspects] = None,
    ) -> List[TaskingResult]:
        """
            This is a special wait function that checks all tasks in a list of promises to see if they
            are complete, without blocking on a single task.  It also can poll for progress and report
            progress of the tasks if a summary_progress parameter is provided.

            :returns: A list of :class:`TaskingResult` objects for the completed taskings.
        """

        if aspects is None:
            aspects = self._aspects

        # We should always have a completion_timeout and completion_interval, if we don't
        # something is wrong
        timeout = aspects.completion_timeout
        interval = aspects.completion_interval

        now_time = datetime.now()
        start_time = now_time
        end_time = start_time + timedelta(seconds=timeout)

        wait_on = [np for np in promises]
        not_ready = []

        while True:

            # Loop through our promises and check the status of the results
            while len(wait_on) > 0:
                np = wait_on.pop()
                completed = np.is_task_complete()
                if not completed:
                    not_ready.append(np)

            if len(not_ready) == 0:
                # We are done, every tasking is completed
                break
            else:
                # Reset our wait lists so we can circle back
                # after a short word from our sponsers, even
                # though some of promises may have completed
                # we still want to visit them because it will
                # update the last session activity on the tasker
                # server
                wait_on = [p for p in promises]
                not_ready = []

            now_time = datetime.now()
            if now_time > end_time:
                err_msg_lines = ["Timeout: Waiting for taskings to complete."]
                errmsg = os.linesep.join(err_msg_lines)
                raise TimeoutError(errmsg)

            time.sleep(interval)

        # If we made it here, we didn't timeout, that means we should
        # have a result from each tasking in our promise objects
        results = []
        for np in promises:
            nxtres = np.get_result()
            results.append(nxtres)

        return results

    def _raise_completed_without_event(self, promise: TaskingResultPromise, event_name: str):
        """
            Raises the error for a tasking that finished without firing the event that is waited for.

            :param promise: The promise of the finished tasking.
            :param event_name: The name of the event that is waited for.

            :raises RuntimeError: Always, with the formatted result of the tasking.
        """

        err_msg_lines = [
            f"Task is complete but we are still waiting on event name={event_name}. A task likely had an error.",
            "TASK RESULT:"
        ]

        result = promise.get_result()
        result_fmt_lines = result.format_result()
        result_fmt_lines = indent_lines_list(result_fmt_lines, 1)

        err_msg_lines.extend(result_fmt_lines)

        err_msg = os.linesep.join(err_msg_lines)
        raise RuntimeError(err_msg)


class ProcessTaskerController(TaskerController):
    """
        Spawns and manages local tasker server processes.
    """

    def __init__(
        self,
        logging_directory: Optional[str] = None,
        aspects: Optional[TaskerAspects] = DEFAULT_TASKER_ASPECTS,
    ):
        """
            Initialize a :class:`ProcessTaskerController`.
            
            :param logging_directory: Directory where server logs are written.
            :param aspects: Default tasker aspects for spawned processes.
        """

        super().__init__(logging_directory=logging_directory, aspects=aspects)

        self._svr_manager: List[TaskerServerManager] = []
        self._svr_proxies: List[TaskerService] = []
        return

    def start_tasker_network(
        self,
        node_count=5,
        output_directory: Optional[str] = None,
        log_level: Optional[int] = logging.DEBUG,
    ):
        """
            Starts a number of local tasker server processes.
            
            :param node_count: Number of tasker nodes to start.
            :param output_directory: Optional directory for task output.
            :param log_level: Logging level for the servers.
        """

        if self._network_started:
            errmsg = "A task network has already been started."
            raise SemanticError(errmsg)

        self._network_started = True

        for nindex in range(node_count):
            # The controller only talks to its own child processes, which run unauthenticated
            # servers, so they are bound to the loopback interface.
            svr_mgr, tasking_svr_proxy = spawn_tasking_server_process(
                ("127.0.0.1", 0), logging_directory=self._logging_directory
            )

            tasking_svr_proxy.start()

            self._svr_manager.append(svr_mgr)
            self._svr_proxies.append(tasking_svr_proxy)

            ipaddr, port = tasking_svr_proxy.get_service_endpoint()
            worker = f"{ipaddr}: {port}"

            node = TaskerNode(ipaddr=ipaddr, port=port)

            wref = str(nindex)

            node.session_open(
                worker=worker,
                wref=wref,
                output_directory=output_directory,
                log_level=log_level,
                aspects=self._aspects,
            )

            self._tasker_nodes.append(node)

        return

    def stop_tasker_network(self):
        """
            Stop all running tasker server processes.
        """
        for node in self._tasker_nodes:
            node.session_close()

        # Shut down the server processes so their listeners do not outlive the network
        for svr_mgr in self._svr_manager:
            svr_mgr.shutdown()

        self._svr_manager.clear()
        self._svr_proxies.clear()

        return
            
            
class ClientTaskerController(TaskerController):
    """
        Uses existing network clients to communicate with remote taskers.
    """

    def __init__(
        self,
        logging_directory: Optional[str] = None,
        aspects: Optional[TaskerAspects] = DEFAULT_TASKER_ASPECTS,
        *,
        tls_credential: Optional[Any] = None,
    ):
        """
            Initialize a :class:`ClientTaskerController`.

            The tasker daemons on the clients only accept mutual-TLS connections.  Pass the landscape
            credential entry that holds the controller's client certificate (``certfile``), its private key
            (``keyfile``) and the CA bundle that signed the node certificates (``ca_certs``), for example a
            ``mutual-tls`` credential (codecraftai-credentials 1.4.0 ``MutualTlsCredential``).  The certificates
            are supplied by the operator; the tasker package never creates a CA.

            :param logging_directory: Directory where client logs are written.
            :param aspects: Default tasker aspects used when executing tasks.
            :param tls_credential: The credential entry with the mutual-TLS material for the tasker nodes.

            :raises ConfigurationError: When the credential does not provide all of the TLS material.
        """
        super().__init__(logging_directory=logging_directory, aspects=aspects)

        self._tls_material = None
        if tls_credential is not None:
            self._tls_material = TaskerTlsMaterial.from_credential(tls_credential)

        return

    def start_tasker_network(
        self,
        clients: Optional[List[INetworkClient]] = None,
        output_directory: Optional[str] = None,
        log_level: Optional[int] = logging.DEBUG,
    ):
        """
            Starts a tasker network using existing client connections.

            :param clients: List of network clients to use.  It is required; it is only optional in
                            the signature so the override matches :meth:`TaskerController.start_tasker_network`.
            :param output_directory: Optional directory for task outputs.
            :param log_level: Logging level for the servers.

            :raises: SemanticError when ``clients`` is not provided or the network was already started.
        """
        if clients is None:
            errmsg_lines = [
                "ClientTaskerController.start_tasker_network requires the 'clients' parameter.",
                "Pass the list of network clients that host the tasker services, for example:",
                "    controller.start_tasker_network(clients, output_directory=output_directory)",
            ]
            errmsg = os.linesep.join(errmsg_lines)
            raise SemanticError(errmsg)

        if self._network_started:
            errmsg = "A task network has already been started."
            raise SemanticError(errmsg)

        self._network_started = True

        tls_kwargs = {}
        if self._tls_material is not None:
            tls_kwargs = {
                "keyfile": self._tls_material.keyfile,
                "certfile": self._tls_material.certfile,
                "ca_certs": self._tls_material.ca_certs,
            }

        for cidx, cl in enumerate(clients):
            node = TaskerClientNode(client=cl, ipaddr=cl.ipaddr, port=TASKER_PORT, **tls_kwargs)

            worker = cl.ipaddr
            wref = str(cidx)

            # This controller takes the node over: close the sessions left behind by a controller that ended
            # without closing its session, so they do not hold the node's session slot (MYT-355).
            node.session_close_all()

            node.session_open(
                worker=worker,
                wref=wref,
                output_directory=output_directory,
                log_level=log_level,
                aspects=self._aspects,
            )

            self._tasker_nodes.append(node)

        return

    def stop_tasker_network(self):
        """
            Close all tasker client sessions.
        """

        for node in self._tasker_nodes:
            node.session_close()

        return
