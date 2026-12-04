"""
    .. module:: taskerservermanager
    :platform: Darwin, Linux, Unix, Windows
    :synopsis: Module containing the :class:`TaskerServerManager` class which is used to create
    a remote :class:`TaskerServer` process.
    
    .. moduleauthor:: Myron Walker <myron.walker@gmail.com>
    
"""

__author__ = "Myron Walker"
__copyright__ = "Copyright 2025, Code Craft AI LLC"
__credits__ = []



from typing import Optional, Tuple

import multiprocessing
import multiprocessing.managers

from ccai.interop.protocols.tasker.taskerserver import (
    TaskerServer,
    resolve_tasker_bind_hostname,
    verify_tasker_bind_is_authenticated,
)


class TaskerServerManager(multiprocessing.managers.SyncManager):
    """
        This is a process manager used for creating a :class:`TaskerServerManager`
        in a remote process that can be communicated with via a proxy.
    """


TaskerServerManager.register("TaskerServer", TaskerServer)


def spawn_tasking_server_process(svc_endpoint: Tuple[str, int], logging_directory: Optional[str] = None, *,
                                 allow_unauthenticated_remote: bool = False) -> Tuple[TaskerServerManager, TaskerServer]:
    """
        Spawns a new :class:`TaskerServer` in a separate process. The spawned server has no
        authenticator, so ``svc_endpoint`` must be a loopback address unless the caller opts out.

        :param svc_endpoint: Tuple of IP address and port to bind the server.
        :param logging_directory: Optional directory for log files.
        :param allow_unauthenticated_remote: Explicit opt-out that allows a non-loopback bind
                                             without an authenticator (isolated lab networks only).

        :returns: A tuple containing the manager and the server proxy.

        :raises SemanticError: When ``svc_endpoint`` is not a loopback address and
                               ``allow_unauthenticated_remote`` is not set.
    """

    ipaddr, port = svc_endpoint
    ipaddr = resolve_tasker_bind_hostname(ipaddr)

    # Check in this process, before the manager process is started, so the error reaches the caller
    verify_tasker_bind_is_authenticated(ipaddr, None, allow_unauthenticated_remote=allow_unauthenticated_remote)

    svr_manager = TaskerServerManager()
    svr_manager.start()

    tasking_svr_proxy = svr_manager.TaskerServer(hostname=ipaddr, port=port, logging_directory=logging_directory,
                                                 allow_unauthenticated_remote=allow_unauthenticated_remote)

    return svr_manager, tasking_svr_proxy

