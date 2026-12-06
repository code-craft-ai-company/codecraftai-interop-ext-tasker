"""
    .. module:: taskerserver
    :platform: Darwin, Linux, Unix, Windows
    :synopsis: Module containing the :class:`TaskerServer` class which is a host server for the
    tasker :class:`TaskerService`.
    
    .. moduleauthor:: Myron Walker <myron.walker@gmail.com>
    
"""

__author__ = "Myron Walker"
__copyright__ = "Copyright 2025, Code Craft AI LLC"
__credits__ = []



from typing import Any, Optional,  Tuple

import ipaddress
import os
import socket
import tempfile
import logging
from ccai.xmodules.xlogging.enhancedloggers import getEnhancedLogger
import threading

from logging.handlers import WatchedFileHandler
from rpyc.utils.server import ThreadedServer

from ccai.errors.exceptions import SemanticError

from ccai.interop.protocols.tasker.taskerservice import TaskerService


TASKER_PROTOCOL_CONFIG = {
    "allow_public_attrs": True,
    "allow_pickle": True,
    "import_custom_exceptions": True,
    "allow_custom_exceptions": True,
    "sync_request_timeout": 60,
    "logger": getEnhancedLogger()
}

LOOPBACK_HOSTNAME_IPV4 = "127.0.0.1"
LOOPBACK_HOSTNAME_IPV6 = "::1"


def resolve_tasker_bind_hostname(hostname: Optional[str], *, ipv6: bool = False,
                                 socket_path: Optional[str] = None) -> Optional[str]:
    """
        Resolve the host name a :class:`TaskerServer` binds. When no host name is given the
        server binds the loopback interface rather than all interfaces.

        :param hostname: The host name requested by the caller or ``None``.
        :param ipv6: True when the server uses IPv6.
        :param socket_path: The unix socket path, when the server binds a unix socket.

        :returns: The host name to bind, or ``None`` when binding a unix socket.
    """
    rtnval = hostname

    if hostname is None and socket_path is None:
        rtnval = LOOPBACK_HOSTNAME_IPV6 if ipv6 else LOOPBACK_HOSTNAME_IPV4

    return rtnval


def is_loopback_bind_hostname(hostname: str, *, ipv6: bool = False) -> bool:
    """
        Determine if every address a host name resolves to for a passive (listening) socket
        is a loopback address. The wildcard (``0.0.0.0``, ``::``, ``""``) is not loopback.

        :param hostname: The host name to check.
        :param ipv6: True when the server uses IPv6.

        :returns: ``True`` if the host name only resolves to loopback addresses.
    """
    family = socket.AF_INET6 if ipv6 else socket.AF_INET

    addrinfo_list = socket.getaddrinfo(hostname, 0, family=family, type=socket.SOCK_STREAM,
                                       proto=socket.IPPROTO_TCP, flags=socket.AI_PASSIVE)

    rtnval = len(addrinfo_list) > 0
    for _, _, _, _, sockaddr in addrinfo_list:
        if not ipaddress.ip_address(sockaddr[0]).is_loopback:
            rtnval = False
            break

    return rtnval


def verify_tasker_bind_is_authenticated(hostname: Optional[str], authenticator: Any, *, ipv6: bool = False,
                                        socket_path: Optional[str] = None,
                                        allow_unauthenticated_remote: bool = False):
    """
        Refuse to serve the tasker service on a non-loopback address without an authenticator.
        The tasker protocol enables pickle and public attributes and the service imports and
        runs caller-named modules, so the authenticator is the only security boundary.

        :param hostname: The host name that will be bound (after :func:`resolve_tasker_bind_hostname`).
        :param authenticator: The RPyC authenticator or ``None``.
        :param ipv6: True when the server uses IPv6.
        :param socket_path: The unix socket path, when the server binds a unix socket.
        :param allow_unauthenticated_remote: Explicit opt-out that allows a non-loopback bind
                                             without an authenticator (isolated lab networks only).

        :raises SemanticError: When a non-loopback bind is requested without an authenticator
                               and without the explicit opt-out.
    """

    if authenticator is None and socket_path is None and not allow_unauthenticated_remote:
        if not is_loopback_bind_hostname(hostname, ipv6=ipv6):
            errmsg_lines = [
                f"Refusing to bind the tasker service to the non-loopback address {hostname!r} without an authenticator.",
                "The tasker RPyC protocol is pickle-enabled and runs caller-named taskings, so an unauthenticated",
                "listener on a reachable interface allows remote code execution. Pass an 'authenticator'",
                "(for example rpyc SSLAuthenticator with ca_certs and cert_reqs=ssl.CERT_REQUIRED), bind",
                f"'{LOOPBACK_HOSTNAME_IPV4}', or pass 'allow_unauthenticated_remote=True' to opt out explicitly."
            ]
            errmsg = os.linesep.join(errmsg_lines)
            raise SemanticError(errmsg)

    return

class TaskerServer(ThreadedServer):
    """
        The :class:`TaskerServer` starts an RPyC server in an internal thread that is capable of handling
        requests for tasking.
    """
    
    TASKER_SERVICE_PORT = 8686


    def __init__(self, hostname=None, ipv6=False, port=TASKER_SERVICE_PORT,
                 backlog=socket.SOMAXCONN, reuse_addr=True, authenticator=None, registrar=None,
                 auto_register=None, protocol_config=TASKER_PROTOCOL_CONFIG, logging_directory: Optional[str]=None,
                 listener_timeout=0.5, socket_path=None, *, allow_unauthenticated_remote: bool = False):
        """
            Initializes the tasker service server.

            :param hostname: Host name to bind. Defaults to the loopback interface; a non-loopback
                             address requires an ``authenticator``.
            :param ipv6: True to use IPv6.
            :param port: Port to bind.
            :param authenticator: RPyC authenticator; required for a non-loopback bind.
            :param logging_directory: Optional directory for log files.
            :param socket_path: Optional unix socket path to bind instead of a TCP address.
            :param allow_unauthenticated_remote: Explicit opt-out that allows a non-loopback bind
                                                 without an authenticator (isolated lab networks only).

            :raises SemanticError: When a non-loopback bind is requested without an authenticator
                                   and without ``allow_unauthenticated_remote=True``.
        """

        hostname = resolve_tasker_bind_hostname(hostname, ipv6=ipv6, socket_path=socket_path)
        verify_tasker_bind_is_authenticated(hostname, authenticator, ipv6=ipv6, socket_path=socket_path,
                                            allow_unauthenticated_remote=allow_unauthenticated_remote)

        if logging_directory is None:
            logging_directory = tempfile.mkdtemp(prefix=f"taskerserver-{os.getpid()}-")

        TaskerService.logging_directory = logging_directory
        TaskerService.taskings_log_directory = os.path.join(logging_directory, f"taskings")

        if not os.path.exists(logging_directory):
            os.makedirs(logging_directory)

        log_file = os.path.join(logging_directory, 'tasker-server.log')
        log_handler = WatchedFileHandler(log_file)
        logging.basicConfig(format=logging.BASIC_FORMAT, level=logging.DEBUG, handlers=[log_handler])
        
        logger = getEnhancedLogger("tasker-server")

        super().__init__(TaskerService, hostname=hostname, ipv6=ipv6, port=port, backlog=backlog, reuse_addr=reuse_addr,
                         authenticator=authenticator, registrar=registrar, auto_register=auto_register,
                         protocol_config=protocol_config, logger=logger, listener_timeout=listener_timeout,
                         socket_path=socket_path)
        
        self._server_thread = None

        return


    def get_service_endpoint(self) -> Tuple[str, int]:
        """
            Return the IP address and port the service is bound to.

            :returns: Tuple containing the IP address and port number.
        """
        ipaddr, port = self.listener.getsockname()
        return ipaddr, port

    def start(self):
        """
            Starts the server request accept thread.  The server is listening when this method returns, so a
            client can connect right away.
        """

        # Listen in the calling thread: a connection made right after 'start' returns is accepted, and a
        # failure to listen is raised to the caller (MYT-736).
        self._listen()
        self._register()

        start_gate = threading.Event()
        start_gate.clear()

        self._server_running = True

        self._server_thread = threading.Thread(
            target=self._service_thread_entry,
            name="tasker",
            args=(start_gate,),
            kwargs={"listening": True},
            daemon=True,
        )
        self._server_thread.start()

        start_gate.wait()

        return

    def serve_forever(self):
        """
            Called when the :class:`TaskerServer` is run from the main thread of
            a service instance.
        """

        self._service_thread_entry()

        return

    def _service_thread_entry(self, start_gate: Optional[threading.Event] = None, listening: bool = False):
        """
            Internal thread entry point used to run the service.

            :param start_gate: Set once the thread runs, when a thread is waiting for it to start.
            :param listening: True when the caller already called '_listen' and '_register'.
        """

        if not listening:
            self._listen()
            self._register()

        # If we were passed a start_gate, it means a thread is waiting for
        # us to kick off.  Set the start_gate to indicate we are running in
        # a new thread
        if start_gate is not None:
            start_gate.set()

        self.logger.info("Service thread starting ...")

        try:

            while self.active:
                self.accept()

        except EOFError:
            pass  # server closed by another thread
        except KeyboardInterrupt:
            print("")
            self.logger.info("keyboard interrupt!")
        finally:
            self.logger.info("Service thread terminating ...")
            self.close()

        return

