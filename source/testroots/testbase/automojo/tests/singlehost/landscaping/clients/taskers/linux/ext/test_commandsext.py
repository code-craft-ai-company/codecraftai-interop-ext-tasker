"""
    Regression tests for the tasker copy of :class:`CommandsExt`.  They cover the result unpacking (``run_cmd``
    returns ``(status, stdout, stderr)``; the methods used to unpack it as ``status, stderr, stdout``, which
    swapped the two streams in the raised :class:`CommandError` and its message) and the fixes ported from the
    landscaping copy: the arguments are quoted for the remote shell, the remote mount point follows POSIX path
    rules and the NFS error message is spelled right.  The CIFS credentials never go on a command line: they
    are written over stdin to a 0600 credentials file in a private staging folder, passed with
    ``-o credentials=<file>`` and removed in a ``finally`` (W10, the landscaping MYT-684 design).  The
    deprecated command-line form of :func:`create_cifs_mount_command` keeps its 1.5.0 output.  The client,
    system context and session are small fakes that script the ``run_cmd`` results.
"""

from typing import List, Optional, Tuple

import ntpath
import os
import shlex

import ccai.testbase as testbase

from ccai.errors.exceptions import CommandError, SemanticError
from ccai.landscaping.clients.taskers.linux.ext.commandsext import (
    CIFS_CREDENTIALS_FILE_NAME,
    CommandsExt,
    create_cifs_mount_command,
)


FAILED_STDOUT = "MY_STDOUT"
FAILED_STDERR = "MY_STDERR"


class FakeSession:
    """
        A session whose ``run_cmd`` returns scripted ``(status, stdout, stderr)`` results in order (success once
        they run out) and records the commands and the ``stdin`` it was given.
    """

    def __init__(self, results: List[Tuple[int, str, str]]):
        self.results = list(results)
        self.commands: List[str] = []
        self.stdins: List[Optional[str]] = []
        self.checked_directories: List[str] = []
        return

    def __enter__(self) -> "FakeSession":
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> bool:
        return False

    def directory_exists(self, path: str) -> bool:
        self.checked_directories.append(path)
        return True

    def run_cmd(self, command: str, *, stdin: Optional[str] = None) -> Tuple[int, str, str]:
        self.commands.append(command)
        self.stdins.append(stdin)
        rtnval = (0, "", "")
        if len(self.results) > 0:
            rtnval = self.results.pop(0)
        return rtnval


class FakeSystemContext:
    """
        A system context that opens the one fake session.
    """

    def __init__(self, session: FakeSession):
        self._session = session
        return

    def open_session(self, basis_session: Optional[object] = None) -> FakeSession:
        return self._session


class FakeClient:
    """
        A client exposing the members :class:`CommandsExt` uses.
    """

    def __init__(self, session: FakeSession):
        self.ipaddr = "1.2.3.4"
        self._sysctx = FakeSystemContext(session)
        return

    def get_default_system_context(self) -> FakeSystemContext:
        return self._sysctx


def _assert_streams_in_order(raised: Optional[CommandError]):
    """
        Checks that the raised error carries stdout and stderr in their own fields and message sections.

        :param raised: The error raised by the method under test.
    """
    testbase.assert_true(raised is not None, "CommandError raised for the failing command")
    testbase.assert_equal(raised.status, 1)
    testbase.assert_equal(raised.stdout, FAILED_STDOUT)
    testbase.assert_equal(raised.stderr, FAILED_STDERR)

    message = str(raised)
    stdout_section = message.index("STDOUT:")
    stdout_text = message.index(FAILED_STDOUT)
    stderr_section = message.index("STDERR:")
    stderr_text = message.index(FAILED_STDERR)
    testbase.assert_true(stdout_section < stdout_text < stderr_section, "stdout text reported under the STDOUT section")
    testbase.assert_true(stderr_section < stderr_text, "stderr text reported under the STDERR section")
    return


def test_cifs_mount_reports_stdout_and_stderr_in_order():
    """
        A failing CIFS mount command reports its stdout and stderr in the right fields.
    """
    session = FakeSession([(0, "", ""), (1, FAILED_STDOUT, FAILED_STDERR)])
    client = FakeClient(session)
    cmd_ext = CommandsExt(client)

    raised = None
    try:
        cmd_ext.cifs_mount("//server/share", "/mnt/point")
    except CommandError as xcpt:
        raised = xcpt

    testbase.assert_equal(len(session.commands), 2)
    _assert_streams_in_order(raised)

    return


def test_nfs_mount_reports_stdout_and_stderr_in_order():
    """
        A failing mount point creation for an NFS mount reports its stdout and stderr in the right fields.
    """
    session = FakeSession([(1, FAILED_STDOUT, FAILED_STDERR)])
    client = FakeClient(session)
    cmd_ext = CommandsExt(client)

    raised = None
    try:
        cmd_ext.nfs_mount("nfshost", "/export", "/mnt/point")
    except CommandError as xcpt:
        raised = xcpt

    _assert_streams_in_order(raised)

    return


def test_system_logger_reports_stdout_and_stderr_in_order():
    """
        A failing logger command reports its stdout and stderr in the right fields.
    """
    session = FakeSession([(1, FAILED_STDOUT, FAILED_STDERR)])
    client = FakeClient(session)
    cmd_ext = CommandsExt(client)

    raised = None
    try:
        cmd_ext.system_logger("hello")
    except CommandError as xcpt:
        raised = xcpt

    _assert_streams_in_order(raised)

    return


def test_umount_reports_stdout_and_stderr_in_order():
    """
        A failing unmount command reports its stdout and stderr in the right fields.
    """
    session = FakeSession([(1, FAILED_STDOUT, FAILED_STDERR)])
    client = FakeClient(session)
    cmd_ext = CommandsExt(client)

    raised = None
    try:
        cmd_ext.umount("/mnt/point")
    except CommandError as xcpt:
        raised = xcpt

    _assert_streams_in_order(raised)

    return


def test_cifs_mount_without_credentials_has_no_mount_option():
    """
        A CIFS mount without credentials does not pass an empty ``-o`` option.
    """
    session = FakeSession([(0, "", ""), (0, "", "")])
    client = FakeClient(session)
    cmd_ext = CommandsExt(client)

    cmd_ext.cifs_mount("//server/share", "/mnt/point")

    mount_argv = shlex.split(session.commands[1])
    testbase.assert_equal(mount_argv, ["mount", "-t", "cifs", "//server/share", "/mnt/point"])
    return


def test_cifs_mount_rejects_a_comma_in_the_username_or_domain():
    """
        A comma in the user name or the domain cannot be passed to mount.cifs, so it raises a SemanticError
        naming the option before any command runs on the client.
    """
    for username, domain, option_name in [("my,user", None, "username"), ("myuser", "my,domain", "domain")]:
        session = FakeSession([])
        client = FakeClient(session)
        cmd_ext = CommandsExt(client)

        raised = None
        try:
            cmd_ext.cifs_mount("//server/share", "/mnt/point", username=username, password="pass", domain=domain)
        except SemanticError as xcpt:
            raised = xcpt

        testbase.assert_true(raised is not None, f"SemanticError raised for a comma in the {option_name}")
        testbase.assert_true(f"'{option_name}' cannot contain a comma" in str(raised), "the error names the option")
        testbase.assert_equal(session.commands, [])

    return


def _mount_with_password(password: str, results=None, username: Optional[str] = "myuser",
                         domain: Optional[str] = None) -> Tuple[FakeSession, Optional[CommandError]]:
    session = FakeSession(results or [])
    client = FakeClient(session)
    cmd_ext = CommandsExt(client)

    raised = None
    try:
        cmd_ext.cifs_mount("//server/share", "/mnt/point", username=username, password=password, domain=domain)
    except CommandError as xcpt:
        raised = xcpt

    return session, raised


def test_cifs_mount_writes_the_credentials_file_over_stdin():
    """
        MYT-684 pattern (W10): the credentials are written over stdin to a 0600 file in a private staging folder,
        the share is mounted with ``-o credentials=<file>`` and the folder is removed; no command holds the
        password.
    """
    session, raised = _mount_with_password("mypass", domain="mydomain")

    testbase.assert_true(raised is None, f"the mount succeeds: {raised}")
    testbase.assert_equal(len(session.commands), 5)

    mkdir_argv = shlex.split(session.commands[1])
    testbase.assert_equal(mkdir_argv[:3], ["mkdir", "-m", "700"])
    staging_folder = mkdir_argv[3]
    testbase.assert_true(staging_folder.startswith("/tmp/"), f"the staging folder is in /tmp: {staging_folder}")
    credentials_file = f"{staging_folder}/{CIFS_CREDENTIALS_FILE_NAME}"

    testbase.assert_equal(session.commands[2], f"umask 077 && cat > {shlex.quote(credentials_file)}")
    testbase.assert_equal(session.stdins[2], "username=myuser\npassword=mypass\ndomain=mydomain\n")

    testbase.assert_equal(shlex.split(session.commands[3]),
                          ["mount", "-t", "cifs", "-o", f"credentials={credentials_file}", "//server/share", "/mnt/point"])
    testbase.assert_equal(shlex.split(session.commands[4]), ["rm", "-fr", staging_folder])

    for cmd in session.commands:
        testbase.assert_equal("mypass" in cmd, False, f"password on a command line: {cmd}")
    testbase.assert_equal([i for i, stdin in enumerate(session.stdins) if stdin is not None], [2])
    return


def test_cifs_mount_staging_folder_is_new_for_every_mount():
    """
        The staging folder has an unpredictable name, new for every mount.
    """
    first, _ = _mount_with_password("mypass")
    second, _ = _mount_with_password("mypass")

    testbase.assert_true(first.commands[1] != second.commands[1], "the staging folder name is reused")
    return


def test_cifs_mount_passes_credential_characters_literally():
    """
        Spaces, quotes, backslashes, commas, '=' and shell metacharacters in the credentials reach the credentials
        file unchanged, since it is written over stdin and not through the shell.
    """
    password = 'pa"ss\\$(id)=x\'y,z'
    session, raised = _mount_with_password(password, username="my user")

    testbase.assert_true(raised is None, f"the mount succeeds: {raised}")
    testbase.assert_equal(session.stdins[2], f"username=my user\npassword={password}\n")
    return


def test_cifs_mount_rejects_a_line_break_in_the_credentials():
    """
        A line break in a credential would start a new line of the credentials file, so it is refused before
        any command runs, and the error does not show the value.
    """
    session = FakeSession([])
    client = FakeClient(session)
    cmd_ext = CommandsExt(client)

    raised = None
    try:
        cmd_ext.cifs_mount("//server/share", "/mnt/point", username="myuser", password="pa\nss")
    except SemanticError as xcpt:
        raised = xcpt

    testbase.assert_true(raised is not None, "SemanticError raised for a line break in the password")
    testbase.assert_equal("pa\nss" in str(raised), False)
    testbase.assert_equal(session.commands, [])
    return


def test_cifs_mount_failure_has_no_password_and_removes_the_credentials():
    """
        A failing mount reports the mount command, which holds no password, and the staging folder with the
        credentials file is still removed.
    """
    results = [(0, "", ""), (0, "", ""), (0, "", ""), (1, FAILED_STDOUT, FAILED_STDERR), (0, "", "")]
    session, raised = _mount_with_password("s3cret,value", results=results)

    testbase.assert_true(raised is not None, "CommandError raised for the failing mount")
    message = str(raised)
    testbase.assert_equal("s3cret" in message, False)
    testbase.assert_true("credentials=" in message, "the reported command is the credentials-file mount")
    testbase.assert_equal(shlex.split(session.commands[-1])[:2], ["rm", "-fr"])
    return


def test_cifs_mount_failing_credentials_write_removes_the_staging_folder():
    """
        When the credentials file cannot be written, the error has no password, no mount is attempted and the
        staging folder is removed.
    """
    results = [(0, "", ""), (0, "", ""), (1, "", "cat: permission denied"), (0, "", "")]
    session, raised = _mount_with_password("s3cret-value", results=results)

    testbase.assert_true(raised is not None, "CommandError raised for the failing write")
    testbase.assert_equal("s3cret" in str(raised), False)
    testbase.assert_equal(len(session.commands), 4)
    testbase.assert_equal(shlex.split(session.commands[-1])[:2], ["rm", "-fr"])
    return


def test_deprecated_mount_command_keeps_the_credentials_option():
    """
        Compatibility: create_cifs_mount_command with credentials (deprecated) still builds the 1.5.0 command,
        unquoted values in one comma separated ``-o`` option.
    """
    mnt_cmd = create_cifs_mount_command("//server/share", "/mnt/point", username="myuser", password="mypass",
                                        domain="mydomain")

    expected_argv = [
        "mount", "-t", "cifs", "-o", "username=myuser,password=mypass,domain=mydomain",
        "//server/share", "/mnt/point"
    ]
    testbase.assert_equal(shlex.split(mnt_cmd), expected_argv)
    return


def test_deprecated_mount_command_passes_a_password_with_a_comma_in_the_environment():
    """
        Compatibility: the deprecated form still passes a password with a comma in PASSWD, and redacts it.
    """
    mnt_cmd = create_cifs_mount_command("//server/share", "/mnt/point", username="myuser", password="pa,ss",
                                        domain="mydomain")
    expected_argv = [
        "env", "PASSWD=pa,ss", "mount", "-t", "cifs", "-o", "username=myuser,domain=mydomain",
        "//server/share", "/mnt/point"
    ]
    testbase.assert_equal(shlex.split(mnt_cmd), expected_argv)

    reported = create_cifs_mount_command("//server/share", "/mnt/point", username="myuser", password="pa,ss",
                                         redact_password=True)
    testbase.assert_true(reported.startswith("env 'PASSWD=***' mount -t cifs -o username=myuser"), reported)
    return


def test_mount_command_refuses_a_credentials_file_with_credentials():
    """
        ``credentials_file`` cannot be combined with the deprecated credentials arguments.
    """
    raised = None
    try:
        create_cifs_mount_command("//server/share", "/mnt/point", password="mypass", credentials_file="/tmp/x/c")
    except SemanticError as xcpt:
        raised = xcpt

    testbase.assert_true(raised is not None, "SemanticError raised")
    testbase.assert_equal("mypass" in str(raised), False)
    return


def test_cifs_mount_quotes_the_mount_point():
    """
        A mount point with a space is passed to ``mkdir`` and ``mount`` as one argument.
    """
    session = FakeSession([(0, "", ""), (0, "", "")])
    client = FakeClient(session)
    cmd_ext = CommandsExt(client)

    cmd_ext.cifs_mount("//server/share", "/mnt/my share")

    testbase.assert_equal(shlex.split(session.commands[0]), ["mkdir", "-p", "/mnt/my share"])
    testbase.assert_equal(shlex.split(session.commands[1])[-1], "/mnt/my share")
    return


def test_cifs_mount_checks_the_remote_parent_directory_with_posix_rules():
    """
        The parent of the remote mount point is found with POSIX path rules even when the controller's
        ``os.path`` follows Windows rules, where a backslash is also a separator.
    """
    session = FakeSession([(0, "", ""), (0, "", "")])
    client = FakeClient(session)
    cmd_ext = CommandsExt(client)

    local_path_module = os.path
    os.path = ntpath
    try:
        cmd_ext.cifs_mount("//server/share", "/mnt/back\\slash")
    finally:
        os.path = local_path_module

    testbase.assert_equal(session.checked_directories, ["/mnt"])
    return


def test_nfs_mount_quotes_its_arguments():
    """
        The NFS source and the mount point are each passed as one quoted argument.
    """
    session = FakeSession([(0, "", ""), (0, "", "")])
    client = FakeClient(session)
    cmd_ext = CommandsExt(client)

    cmd_ext.nfs_mount("nfshost", "/export/my data", "/mnt/my point")

    testbase.assert_equal(shlex.split(session.commands[0]), ["mkdir", "-p", "/mnt/my point"])
    testbase.assert_equal(shlex.split(session.commands[1]), ["mount", "-t", "nfs", "nfshost:/export/my data", "/mnt/my point"])
    return


def test_nfs_mount_failure_message_names_the_nfs_mount():
    """
        The error for a failing NFS mount names an "nfs" export (it used to read "nfsmoun").
    """
    session = FakeSession([(0, "", ""), (1, FAILED_STDOUT, FAILED_STDERR)])
    client = FakeClient(session)
    cmd_ext = CommandsExt(client)

    raised = None
    try:
        cmd_ext.nfs_mount("nfshost", "/export", "/mnt/point")
    except CommandError as xcpt:
        raised = xcpt

    testbase.assert_true(raised is not None, "CommandError raised for the failing mount")
    message = str(raised)
    testbase.assert_true("Error attempting to mount nfs export=/export on mpoint=/mnt/point." in message,
                         "the error names the nfs export")
    testbase.assert_equal("nfsmoun " in message, False)
    return


def test_system_logger_passes_the_message_as_one_argument():
    """
        A message with quotes and shell metacharacters reaches ``logger`` as one literal argument.
    """
    session = FakeSession([(0, "", "")])
    client = FakeClient(session)
    cmd_ext = CommandsExt(client)

    message = 'say "hi" $(reboot) `id`; exit'
    cmd_ext.system_logger(message)

    testbase.assert_equal(shlex.split(session.commands[0]), ["sudo", "logger", message])
    return


def test_umount_quotes_the_mount_point_and_splits_the_flags():
    """
        The unmount flags are passed as separate arguments and the mount point as one quoted argument.
    """
    session = FakeSession([(0, "", ""), (0, "", "")])
    client = FakeClient(session)
    cmd_ext = CommandsExt(client)

    cmd_ext.umount("/mnt/my point", flags="-f -l")
    cmd_ext.umount("/mnt/point")

    testbase.assert_equal(session.commands[0], "umount -f -l '/mnt/my point'")
    testbase.assert_equal(session.commands[1], "umount /mnt/point")
    return
