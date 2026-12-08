"""
    Regression tests for :class:`ConfigureExt` and the tasker systemd unit template: the sudo password goes to
    ``sudo -S`` over the command's standard input, never on a command line or in an error (MYT-007), the unit is staged in private directories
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
    create_sudo_stdin_command,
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
        self.stdins: List[Optional[str]] = []
        self.pushes: List[PushRecord] = []
        return

    def __enter__(self) -> "FakeSession":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> bool:
        return False

    def run_cmd(self, command: str, *args, **kwargs) -> Tuple[int, str, str]:
        self.commands.append(command)
        self.stdins.append(kwargs.get("stdin"))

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
        self.open_kwargs: List[Dict[str, object]] = []
        return

    def open_session(self, basis_session: Optional[object] = None, **kwargs) -> FakeSession:
        self.open_kwargs.append(dict(kwargs))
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


def test_sudo_password_goes_over_stdin():
    """
        MYT-007: every sudo command reads the password from its standard input ('sudo -S'), and the password is
        on no command line.
    """
    # The sudoers file does not exist ("1"), then usermod and visudo succeed.
    session = FakeSession([(0, "1\n", ""), (0, "", ""), (0, "", "")])
    client = FakeClient(session)
    ext = ConfigureExt(client)

    ext.enabled_no_password_sudo(sudo_username="auto", sudo_password=SECRET_PASSWORD)

    testbase.assert_equal(len(session.commands), 3)
    for cmd, stdin in zip(session.commands, session.stdins):
        testbase.assert_true(cmd.startswith("sudo -S -p '' "), f"the command does not read the password with sudo -S: {cmd}")
        testbase.assert_equal(SECRET_PASSWORD in cmd, False, f"password on the command line: {cmd}")
        testbase.assert_equal(stdin, SECRET_PASSWORD + "\n")
    return


def test_sudo_password_stdin_uses_an_exec_session():
    """
        MYT-007: the commands with a password on stdin run on a non-interactive session without a PTY, where
        each command has its own exec channel and standard input.
    """
    session = FakeSession([(0, "0\n", "")])
    client = FakeClient(session)
    ext = ConfigureExt(client)

    ext.enabled_no_password_sudo(sudo_username="auto", sudo_password=SECRET_PASSWORD)

    testbase.assert_equal(client.ssh.open_kwargs, [{"interactive": False, "pty_params": None}])
    testbase.assert_equal(session.stdins, [SECRET_PASSWORD + "\n"])
    return


def test_sudo_password_not_in_command_error():
    """
        MYT-007: when usermod fails, the CommandError reports the command, which has no password in it.
    """
    session = FakeSession([(0, "1\n", ""), (1, "", "usermod: failure")])
    client = FakeClient(session)
    ext = ConfigureExt(client)

    err = _raises(lambda: ext.enabled_no_password_sudo(sudo_username="auto", sudo_password=SECRET_PASSWORD),
                  CommandError)

    testbase.assert_true(err is not None, "CommandError raised for the failing usermod")
    testbase.assert_equal(SECRET_PASSWORD in str(err), False)
    testbase.assert_true("sudo -S -p '' usermod -aG sudo auto" in str(err), f"the failing command is reported: {err}")
    return


def test_rhel_family_host_falls_back_to_the_wheel_group():
    """
        RHEL-family hosts have no 'sudo' group: usermod exits 6 ("specified user or group doesn't exist"), the
        user is added to 'wheel' instead, and the sudoers drop-in is still written.
    """
    session = FakeSession([(0, "1\n", ""), (6, "", "usermod: group 'sudo' does not exist"), (0, "", ""), (0, "", "")])
    client = FakeClient(session)
    ext = ConfigureExt(client)

    ext.enabled_no_password_sudo(sudo_username="auto", sudo_password=SECRET_PASSWORD)

    testbase.assert_equal(len(session.commands), 4)
    testbase.assert_true(session.commands[1].endswith("usermod -aG sudo auto"), session.commands[1])
    testbase.assert_true(session.commands[2].endswith("usermod -aG wheel auto"), session.commands[2])
    testbase.assert_true("visudo -f" in session.commands[3], session.commands[3])
    for cmd in session.commands:
        testbase.assert_equal(SECRET_PASSWORD in cmd, False, f"password on the command line: {cmd}")
    return


def test_missing_sudo_and_wheel_groups_raise_naming_the_wheel_command():
    """
        When neither group exists the CommandError reports the 'wheel' attempt and no sudoers file is written.
    """
    session = FakeSession([(0, "1\n", ""), (6, "", "no sudo group"), (6, "", "no wheel group")])
    client = FakeClient(session)
    ext = ConfigureExt(client)

    err = _raises(lambda: ext.enabled_no_password_sudo(sudo_username="auto", sudo_password=SECRET_PASSWORD),
                  CommandError)

    testbase.assert_true(err is not None, "CommandError raised when no admin group exists")
    testbase.assert_true("usermod -aG wheel auto" in str(err), f"the failing command is reported: {err}")
    testbase.assert_equal(SECRET_PASSWORD in str(err), False)
    testbase.assert_equal(len(session.commands), 3)
    return


def test_failed_sudoers_check_is_reported_without_the_password():
    """
        MYT-007: the status of the sudoers check is checked before its output is parsed, and the error has no
        password in it.
    """
    session = FakeSession([(1, "", "sudo: 1 incorrect password attempt")])
    client = FakeClient(session)
    ext = ConfigureExt(client)

    err = _raises(lambda: ext.enabled_no_password_sudo(sudo_username="auto", sudo_password=SECRET_PASSWORD),
                  CommandError)

    testbase.assert_true(err is not None, "CommandError raised for the failing sudoers check")
    testbase.assert_equal(SECRET_PASSWORD in str(err), False)
    testbase.assert_equal(SECRET_PASSWORD in repr(err), False)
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


def test_sudoers_drop_in_name_is_usable_for_a_dotted_user():
    """
        MYT-864 (landscaping pattern): sudo skips drop-in files whose names contain '.', so the file for user
        'first.last' is named with '_' while the rule inside keeps the real user name.
    """
    session = FakeSession([(0, "1\n", ""), (0, "", ""), (0, "", "")])
    client = FakeClient(session)
    ext = ConfigureExt(client)

    ext.enabled_no_password_sudo(sudo_username="first.last", sudo_password=SECRET_PASSWORD)

    joined = "\n".join(session.commands)
    testbase.assert_true("/etc/sudoers.d/77-automation-first_last" in joined,
                         f"drop-in is not named with '_': {joined}")
    testbase.assert_equal("/etc/sudoers.d/77-automation-first.last" in joined, False,
                          f"drop-in is named with the '.': {joined}")
    return


def test_deprecated_sudo_stdin_command_keeps_its_1_5_0_behaviour():
    """
        Compatibility: the deprecated create_sudo_stdin_command keeps its 1.5.0 signature and output (password
        quoted in a pipe, or redacted for reporting); enabled_no_password_sudo no longer uses it.
    """
    cmd = create_sudo_stdin_command(SECRET_PASSWORD, "usermod -aG sudo auto")
    testbase.assert_equal(cmd, f"printf '%s\\n' {shlex.quote(SECRET_PASSWORD)} | sudo -S usermod -aG sudo auto")

    reported = create_sudo_stdin_command(SECRET_PASSWORD, "usermod -aG sudo auto", redact_password=True)
    testbase.assert_equal(reported, f"printf '%s\\n' {shlex.quote(REDACTED_PASSWORD)} | sudo -S usermod -aG sudo auto")
    return
