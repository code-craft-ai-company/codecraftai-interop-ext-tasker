"""
    Regression tests for :class:`ConfigureExt` and the tasker systemd unit template: the sudo password is quoted
    on the remote command line and redacted from errors (MYT-007), the unit is staged in private directories
    locally (MYT-270) and on the node (MYT-295), the unit declares its runtime directory (MYT-556) and the
    operator-supplied mutual-TLS material of the node is deployed and configured (MYT-041).  The client and the
    SSH session are small fakes that script the ``run_cmd`` results.
"""

from typing import Callable, Dict, List, Optional, Tuple

import os
import shlex
import tempfile

import ccai.testbase as testbase

from ccai.errors.exceptions import CommandError, ConfigurationError, SemanticError
from ccai.landscaping.clients.taskers.linux.ext.configureext import (
    ConfigureExt,
    FILE_TASKER_SERVICE_SVC_TEMPLATE,
    REDACTED_PASSWORD,
)


SECRET_PASSWORD = "pa ss;touch /tmp/x"

REMOTE_STAGING_DIR = "/tmp/tmp.Ab12Cd34"


class PushRecord:
    """
        What a ``file_push`` call was given, and the local file's state at the time of the push.
    """

    def __init__(self, local: str, remote: str):
        self.local = local
        self.remote = remote
        self.content = None
        if os.path.isfile(local):
            with open(local, "r") as lf:
                self.content = lf.read()
        return


class FakeSession:
    """
        A session whose ``run_cmd`` answers the commands that need an answer ('echo "$HOME"', 'mktemp -d') and
        returns scripted ``(status, stdout, stderr)`` results in order for the other commands.
    """

    def __init__(self, results: Optional[List[Tuple[int, str, str]]] = None,
                 overrides: Optional[Dict[str, Tuple[int, str, str]]] = None):
        self.results = list(results or [])
        self.overrides = dict(overrides or {})
        self.commands: List[str] = []
        self.pushes: List[PushRecord] = []
        return

    def __enter__(self) -> "FakeSession":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> bool:
        return False

    def run_cmd(self, command: str, *args, **kwargs) -> Tuple[int, str, str]:
        self.commands.append(command)

        rtnval = (0, "", "")
        for prefix, result in self.overrides.items():
            if command.startswith(prefix):
                rtnval = result
                break
        else:
            if command.startswith('echo "$HOME"'):
                rtnval = (0, "/home/auto\n", "")
            elif command.startswith("mktemp -d"):
                rtnval = (0, f"{REMOTE_STAGING_DIR}\n", "")
            elif command.startswith("systemctl is-active"):
                rtnval = (3, "", "")
            elif len(self.results) > 0:
                rtnval = self.results.pop(0)

        return rtnval

    def file_push(self, local: str, remote: str):
        self.pushes.append(PushRecord(local, remote))
        return


class FakeSsh:

    def __init__(self, session: FakeSession):
        self._session = session
        return

    def open_session(self, basis_session: Optional[object] = None) -> FakeSession:
        return self._session


class FakeClient:
    """
        A client exposing the members :class:`ConfigureExt` uses.
    """

    def __init__(self, session: FakeSession):
        self.ipaddr = "1.2.3.4"
        self.ssh = FakeSsh(session)
        return


def _raises(func: Callable, extype) -> Optional[BaseException]:
    rtnval = None
    try:
        func()
    except extype as err:
        rtnval = err
    return rtnval


def test_sudo_password_is_passed_quoted():
    """
        MYT-007: the password reaches the remote shell as one quoted argument, never interpolated raw.
    """
    # The sudoers file does not exist ("1"), then usermod and visudo succeed.
    session = FakeSession([(0, "1\n", ""), (0, "", ""), (0, "", "")])
    client = FakeClient(session)
    ext = ConfigureExt(client)

    ext.enabled_no_password_sudo(sudo_username="auto", sudo_password=SECRET_PASSWORD)

    testbase.assert_equal(len(session.commands), 3)
    for cmd in session.commands:
        testbase.assert_equal(f"echo {SECRET_PASSWORD} |" in cmd, False, f"password interpolated unquoted: {cmd}")
        testbase.assert_true(SECRET_PASSWORD in shlex.split(cmd), f"password not passed as one argument: {cmd}")
    return


def test_sudo_password_not_in_command_error():
    """
        MYT-007: when usermod fails, the CommandError text reports the command with the password redacted.
    """
    session = FakeSession([(0, "1\n", ""), (1, "", "usermod: failure")])
    client = FakeClient(session)
    ext = ConfigureExt(client)

    err = _raises(lambda: ext.enabled_no_password_sudo(sudo_username="auto", sudo_password=SECRET_PASSWORD),
                  CommandError)

    testbase.assert_true(err is not None, "CommandError raised for the failing usermod")
    testbase.assert_equal(SECRET_PASSWORD in str(err), False)
    testbase.assert_true(REDACTED_PASSWORD in str(err), "the reported command shows the redacted password")
    return


def test_failed_sudoers_check_is_reported_without_the_password():
    """
        MYT-007: the status of the sudoers check is checked before its output is parsed.
    """
    session = FakeSession([(1, "", "sudo: incorrect password")])
    client = FakeClient(session)
    ext = ConfigureExt(client)

    err = _raises(lambda: ext.enabled_no_password_sudo(sudo_username="auto", sudo_password=SECRET_PASSWORD),
                  CommandError)

    testbase.assert_true(err is not None, "CommandError raised for the failing sudoers check")
    testbase.assert_equal(SECRET_PASSWORD in str(err), False)
    testbase.assert_equal(len(session.commands), 1)
    return


def test_sudo_username_without_password_is_refused():
    """
        MYT-007: a sudo user name without a password is refused instead of sending the literal 'None'.
    """
    session = FakeSession()
    client = FakeClient(session)
    ext = ConfigureExt(client)

    err = _raises(lambda: ext.enabled_no_password_sudo(sudo_username="auto"), SemanticError)

    testbase.assert_true(err is not None, "SemanticError raised for the missing password")
    testbase.assert_equal(session.commands, [])
    return


def _create_tls_files() -> Dict[str, str]:
    tmpdir = tempfile.mkdtemp()
    files = {}
    for name in ("node.crt", "node.key", "ca.crt"):
        fpath = os.path.join(tmpdir, name)
        with open(fpath, "w") as tf:
            tf.write(f"-----BEGIN {name}-----\n")
        files[name] = fpath
    return files


def _configure_with_tls(session: FakeSession):
    files = _create_tls_files()
    client = FakeClient(session)
    ext = ConfigureExt(client)
    ext.configure_tasker_service("~/repo", sudo_username="auto", tls_certfile=files["node.crt"],
                                 tls_keyfile=files["node.key"], tls_ca_certs=files["ca.crt"])
    return files


def test_configure_tasker_service_deploys_the_node_tls_material():
    """
        MYT-041: the operator-supplied node certificate, key and CA bundle are deployed to /opt/tasker, made
        readable by their owner only, and tasker.conf names them in the Tls* settings.
    """
    session = FakeSession()
    files = _configure_with_tls(session)

    remote_by_local = {push.local: push.remote for push in session.pushes}
    testbase.assert_equal(remote_by_local[files["node.crt"]], "/opt/tasker/tasker-tls-cert.pem")
    testbase.assert_equal(remote_by_local[files["node.key"]], "/opt/tasker/tasker-tls-key.pem")
    testbase.assert_equal(remote_by_local[files["ca.crt"]], "/opt/tasker/tasker-tls-ca.pem")

    for remote in ("/opt/tasker/tasker-tls-cert.pem", "/opt/tasker/tasker-tls-key.pem", "/opt/tasker/tasker-tls-ca.pem"):
        testbase.assert_true(f"chmod 600 {remote}" in session.commands, f"{remote} restricted to its owner")

    conf_pushes = [push for push in session.pushes if push.remote == "/opt/tasker/tasker.conf"]
    testbase.assert_equal(len(conf_pushes), 1)
    conf = conf_pushes[0].content
    testbase.assert_true("TlsCertFile = /opt/tasker/tasker-tls-cert.pem" in conf, "TlsCertFile configured")
    testbase.assert_true("TlsKeyFile = /opt/tasker/tasker-tls-key.pem" in conf, "TlsKeyFile configured")
    testbase.assert_true("TlsCaCerts = /opt/tasker/tasker-tls-ca.pem" in conf, "TlsCaCerts configured")
    return


def test_configure_tasker_service_without_tls_is_a_configuration_error():
    """
        MYT-041: the daemon refuses to start without mutual TLS, so configuring it without TLS material fails
        right away instead of installing a service that cannot start.
    """
    session = FakeSession()
    client = FakeClient(session)
    ext = ConfigureExt(client)

    err = _raises(lambda: ext.configure_tasker_service("~/repo", sudo_username="auto"), ConfigurationError)

    testbase.assert_true(err is not None, "ConfigurationError raised without TLS material")
    testbase.assert_equal(session.commands, [])
    return


def test_unit_is_staged_in_private_directories():
    """
        MYT-270 / MYT-295: the unit is written to a private local directory that is removed afterwards, staged on
        the node in a 'mktemp -d' directory (not the fixed /tmp/tasker.service), installed owned by root with
        mode 644 and the staging directory is removed.
    """
    session = FakeSession()
    _configure_with_tls(session)

    unit_pushes = [push for push in session.pushes if push.remote.endswith("/tasker.service")]
    testbase.assert_equal(len(unit_pushes), 1)
    unit_push = unit_pushes[0]

    testbase.assert_true(unit_push.content is not None and "ExecStart=" in unit_push.content, "the unit was pushed")
    testbase.assert_true(os.path.basename(os.path.dirname(unit_push.local)).startswith("tasker-service-"),
                         "the local unit is written in its own private directory")
    testbase.assert_equal(os.path.exists(unit_push.local), False)

    testbase.assert_equal(unit_push.remote, f"{REMOTE_STAGING_DIR}/tasker.service")
    testbase.assert_true(f"sudo install -o root -g root -m 644 {REMOTE_STAGING_DIR}/tasker.service "
                         "/etc/systemd/system/tasker.service" in session.commands, "the unit is installed by root")
    testbase.assert_true(f"rm -rf {REMOTE_STAGING_DIR}" in session.commands, "the staging directory is removed")
    return


def test_unit_staging_failure_is_reported():
    """
        MYT-295: a failing 'mktemp -d' on the node is reported instead of pushing to a guessed path.
    """
    session = FakeSession(overrides={"mktemp -d": (1, "", "mktemp: failed")})
    client = FakeClient(session)
    ext = ConfigureExt(client)

    err = _raises(lambda: ext.install_systemd_service("tasker", "auto", "/local/unit.service"), CommandError)

    testbase.assert_true(err is not None, "CommandError raised for the failing mktemp")
    testbase.assert_equal(session.pushes, [])
    return


def test_unit_template_declares_the_runtime_directory():
    """
        MYT-556: /var/run is a tmpfs, so the unit declares RuntimeDirectory=tasker and systemd recreates the PID
        directory at every start.
    """
    with open(FILE_TASKER_SERVICE_SVC_TEMPLATE, "r") as tf:
        content = tf.read()

    testbase.assert_true("RuntimeDirectory=tasker" in content, "the unit template declares RuntimeDirectory=tasker")
    return
