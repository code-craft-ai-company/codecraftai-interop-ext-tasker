import os
import socket
import tempfile
import time
import ccai.testbase as testbase

from ccai.errors.exceptions import SemanticError
from ccai.interop.protocols.tasker.taskerserver import (
    TaskerServer,
    resolve_tasker_bind_hostname,
    verify_tasker_bind_is_authenticated,
)


def _create_server(tmpdir):
    return TaskerServer(
        hostname="localhost",
        port=0,
        registrar=None,
        logging_directory=str(tmpdir)
    )


def test_get_service_endpoint_matches_listener() -> None:
    tmpdir = tempfile.mkdtemp()
    svr = _create_server(tmpdir)
    exp = svr.listener.getsockname()
    ip, port = svr.get_service_endpoint()
    testbase.assert_equal((ip, port), exp)
    svr.close()
    return


def test_start_runs_service_thread() -> None:
    tmpdir = tempfile.mkdtemp()
    svr = _create_server(tmpdir)

    def fake_listen():
        svr.active = True
    def fake_register():
        return
    def fake_accept():
        svr.active = False
        return
    svr._listen = fake_listen
    svr._register = fake_register
    svr.accept = fake_accept

    svr.start()
    svr._server_thread.join(timeout=1)
    testbase.assert_equal(svr._server_thread.is_alive(), False)
    svr.close()
    return


def test_serve_forever_runs_in_current_thread() -> None:
    tmpdir = tempfile.mkdtemp()
    svr = _create_server(tmpdir)

    def fake_listen():
        svr.active = True
    def fake_register():
        return
    def fake_accept():
        svr.active = False
        return
    svr._listen = fake_listen
    svr._register = fake_register
    svr.accept = fake_accept

    svr.serve_forever()
    testbase.assert_equal(svr.active, False)
    svr.close()
    return


def test_default_bind_is_loopback() -> None:
    """
        MYT-001: a :class:`TaskerServer` created without a host name binds the loopback interface,
        not all interfaces. The server is only constructed (bound), it never listens.
    """
    tmpdir = tempfile.mkdtemp()
    svr = TaskerServer(port=0, registrar=None, logging_directory=str(tmpdir))
    try:
        ipaddr, _ = svr.listener.getsockname()
    finally:
        svr.close()
    testbase.assert_equal(ipaddr, "127.0.0.1")
    return


def test_non_loopback_bind_without_authenticator_is_refused() -> None:
    """
        MYT-001: binding all interfaces without an authenticator raises a SemanticError instead of
        opening an unauthenticated, pickle-enabled listener.
    """
    tmpdir = tempfile.mkdtemp()

    raised = None
    svr = None
    try:
        svr = TaskerServer(hostname="0.0.0.0", port=0, registrar=None, logging_directory=str(tmpdir))
    except SemanticError as xcpt:
        raised = xcpt
    finally:
        if svr is not None:
            svr.close()

    testbase.assert_true(raised is not None, "SemanticError raised for an unauthenticated 0.0.0.0 bind")
    testbase.assert_true("allow_unauthenticated_remote" in str(raised), "the error names the explicit opt-out")
    return


def test_bind_check_refuses_every_unauthenticated_wildcard() -> None:
    """
        MYT-001: the wildcard spellings are not loopback and are refused without an authenticator.
    """
    for hostname, ipv6 in (("0.0.0.0", False), ("::", True)):
        raised = None
        try:
            verify_tasker_bind_is_authenticated(hostname, None, ipv6=ipv6)
        except SemanticError as xcpt:
            raised = xcpt
        testbase.assert_true(raised is not None, f"SemanticError raised for hostname={hostname!r}")
    return


def test_bind_check_allows_loopback_authenticator_and_opt_out() -> None:
    """
        MYT-001: loopback binds, authenticated binds (the daemon's mutual-TLS path) and the explicit
        opt-out are accepted.
    """
    verify_tasker_bind_is_authenticated("127.0.0.1", None)
    verify_tasker_bind_is_authenticated("localhost", None)
    verify_tasker_bind_is_authenticated("::1", None, ipv6=True)
    verify_tasker_bind_is_authenticated("0.0.0.0", object())
    verify_tasker_bind_is_authenticated("0.0.0.0", None, allow_unauthenticated_remote=True)
    return


def test_default_hostname_resolves_to_loopback() -> None:
    """
        MYT-001: no host name means loopback for IPv4 and IPv6, and nothing for a unix socket.
    """
    testbase.assert_equal(resolve_tasker_bind_hostname(None), "127.0.0.1")
    testbase.assert_equal(resolve_tasker_bind_hostname(None, ipv6=True), "::1")
    testbase.assert_equal(resolve_tasker_bind_hostname(None, socket_path="/tmp/tasker.sock"), None)
    testbase.assert_equal(resolve_tasker_bind_hostname("0.0.0.0"), "0.0.0.0")
    return


def test_start_returns_only_when_listening() -> None:
    """
        MYT-736: start() returns only once the server listens, so a connection made right after start() is
        not refused.  The window is widened by delaying _listen.
    """
    tmpdir = tempfile.mkdtemp()
    svr = TaskerServer(hostname="127.0.0.1", port=0, logging_directory=os.path.join(tmpdir, "logs"))

    original_listen = svr._listen

    def delayed_listen():
        time.sleep(0.5)
        original_listen()
        return

    svr._listen = delayed_listen
    svr.start()
    try:
        ipaddr, port = svr.get_service_endpoint()
        refused = False
        try:
            sock = socket.create_connection((ipaddr, port), timeout=2)
            sock.close()
        except ConnectionRefusedError:
            refused = True
    finally:
        svr.close()

    testbase.assert_equal(refused, False, "connection refused right after start() returned")
    return
