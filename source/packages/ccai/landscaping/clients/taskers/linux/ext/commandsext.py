"""
    .. module:: commandsext
    :platform: Darwin, Linux, Unix, Windows
    :synopsis: Module containing the commandsext functionality.

    .. moduleauthor:: Myron Walker <myron.walker@gmail.com>
"""

__author__ = "Myron Walker"
__copyright__ = "Copyright 2025, Code Craft AI LLC"
__credits__ = []


from typing import List, Optional, TYPE_CHECKING

import os
import posixpath
import secrets
import shlex
import weakref

from ccai.errors.exceptions import CommandError, SemanticError

from ccai.interop.interfaces.isystemcontext import ISystemContext
from ccai.interop.protocols.ssh.sshsession import SshSession
from ccai.xmodules.xformatting import format_command_result

from ccai.landscaping.clients.linux.ext.configureext import TEMPLATE_REMOTE_STAGING_FOLDER

if TYPE_CHECKING:
    from ccai.landscaping.clients.taskers.linux.linuxtaskerclient import LinuxTaskerClient


# Replaces a password in a command line built by :func:`create_cifs_mount_command` with credentials, for reporting.
REDACTED_PASSWORD = "***"

# The name of the CIFS credentials file inside of the private staging folder of a mount.
CIFS_CREDENTIALS_FILE_NAME = "cifs-credentials"


def check_cifs_credentials(username: Optional[str] = None, password: Optional[str] = None,
                           domain: Optional[str] = None):
    """
        Checks that a set of CIFS credentials can be passed to ``mount.cifs``.

        :meth:`CommandsExt.cifs_mount` writes the credentials, one ``name=value`` per line, to the credentials
        file it passes to ``mount.cifs`` with ``-o credentials=<file>``, so a line break in any of them is
        rejected.  ``mount.cifs`` splits its ``-o`` option on commas, and Windows account and domain names cannot
        contain a comma, so a comma in the user name or the domain is rejected too.  A password may contain
        commas.

        :param username: Optional user name for the share.
        :param password: Optional password for the share.
        :param domain: Optional domain for the share.

        :raises: SemanticError when the credentials are incomplete or cannot be passed to ``mount.cifs``.
    """

    if username is not None and password is None:
        errmsg = "If you provide a username then you must provide a password."
        raise SemanticError(errmsg)

    if domain is not None and username is None:
        errmsg = "If you provide a domain you must provide a username and password."
        raise SemanticError(errmsg)

    for option_name, option_value in [("username", username), ("password", password), ("domain", domain)]:
        if option_value is not None and ("\n" in option_value or "\r" in option_value):
            # The value is not shown, it can be the password.
            errmsg = f"The CIFS '{option_name}' cannot contain a line break, it is written to a credentials file one item per line."
            raise SemanticError(errmsg)

    for option_name, option_value in [("username", username), ("domain", domain)]:
        if option_value is not None and "," in option_value:
            errmsg_lines = [
                f"The CIFS '{option_name}' cannot contain a comma: {option_name}={option_value}",
                "mount.cifs separates its options with commas and cannot parse a comma inside an option",
                "value, and Windows account and domain names cannot contain one.",
            ]
            errmsg = os.linesep.join(errmsg_lines)
            raise SemanticError(errmsg)

    return


def create_cifs_credentials_content(username: Optional[str], password: str, domain: Optional[str] = None) -> str:
    """
        Creates the content of a ``mount.cifs`` credentials file (the ``username=``, ``password=`` and ``domain=``
        lines of the items that are given).  The content holds the password: it is only ever written to the
        standard input of a remote command, never put into a command line, a log or an error.

        :param username: Optional user name for the share.
        :param password: The password for the share.
        :param domain: Optional domain for the share.

        :returns: The content of the credentials file.
        :raises: SemanticError when the credentials cannot be passed to ``mount.cifs``.
    """

    check_cifs_credentials(username=username, password=password, domain=domain)

    lines = []
    if username is not None:
        lines.append(f"username={username}")
    lines.append(f"password={password}")
    if domain is not None:
        lines.append(f"domain={domain}")

    content = "\n".join(lines) + "\n"

    return content


def create_cifs_mount_command(share: str, mpoint: str, username: Optional[str] = None,
                              password: Optional[str] = None, domain: Optional[str] = None,
                              redact_password: bool = False, *, credentials_file: Optional[str] = None) -> str:
    """
        Creates the shell command that mounts a CIFS share.

        With ``credentials_file`` (the remote path of a ``mount.cifs`` credentials file, see
        :func:`create_cifs_credentials_content`) the command passes ``-o credentials=<file>`` and holds no
        credentials; :meth:`CommandsExt.cifs_mount` writes that file over stdin, mounts and removes it.  It
        cannot be combined with ``username``, ``password`` or ``domain``.

        .. deprecated:: 1.6.0
            Passing ``username``, ``password`` or ``domain`` puts the credentials on the command line, where
            they show in the remote process list and in command logging.  Use ``credentials_file`` (or
            :meth:`CommandsExt.cifs_mount`, which does it for you) instead.

        With the deprecated credentials arguments, the credentials are passed as one comma separated ``-o``
        option, ``username=<user>,password=<pass>,domain=<domain>``.  ``mount.cifs`` takes everything after the first '=' as the value and does not
        process quotes, so the values are not quoted inside the option; every argument of the command is
        quoted for the remote shell instead.  ``mount.cifs`` documents that a password containing a comma
        cannot be parsed from the command line but is read correctly from the ``PASSWD`` environment variable,
        which it uses when no password option is given, so such a password is passed with
        ``env PASSWD=<pass> mount ...``.

        :param share: UNC share to mount.
        :param mpoint: Remote mount point.
        :param username: Deprecated: optional user name for the share on the command line.
        :param password: Deprecated: optional password for the share on the command line.
        :param domain: Deprecated: optional domain for the share on the command line.
        :param redact_password: Build the command with the password replaced by ``***``, for reporting.
        :param credentials_file: The remote path of the ``mount.cifs`` credentials file to mount with.

        :returns: The mount command.
        :raises: SemanticError when the credentials cannot be passed to ``mount.cifs``, or ``credentials_file``
                 is combined with credentials or contains a comma.
    """

    check_cifs_credentials(username=username, password=password, domain=domain)

    if credentials_file is not None:
        if username is not None or password is not None or domain is not None:
            errmsg = "Pass either 'credentials_file' or the deprecated 'username', 'password' and 'domain', not both."
            raise SemanticError(errmsg)
        if "," in credentials_file:
            errmsg = f"The CIFS credentials file path cannot contain a comma: credentials_file={credentials_file}"
            raise SemanticError(errmsg)

    command_password = password
    if password is not None and redact_password:
        command_password = REDACTED_PASSWORD

    parts: List[str] = []
    options_list: List[str] = []

    if username is not None:
        options_list.append(f"username={username}")

    if password is not None:
        if "," in password:
            parts.append("env")
            parts.append(f"PASSWD={command_password}")
        else:
            options_list.append(f"password={command_password}")

    if domain is not None:
        options_list.append(f"domain={domain}")

    if credentials_file is not None:
        options_list.append(f"credentials={credentials_file}")

    parts.extend(["mount", "-t", "cifs"])
    if len(options_list) > 0:
        parts.append("-o")
        parts.append(",".join(options_list))
    parts.append(share)
    parts.append(mpoint)

    quoted_parts = [shlex.quote(part) for part in parts]
    mnt_cmd = " ".join(quoted_parts)

    return mnt_cmd


class CommandsExt:
    """
        Provides command execution helpers for a Linux client.
    """

    def __init__(self, client: "LinuxTaskerClient"):
        """
            Creates a :class:`CommandsExt` instance bound to a client.

            :param client: The :class:`LinuxTaskerClient` this extension operates on.
        """
        self._client_ref = weakref.ref(client)
        return

    @property
    def client(self) -> "LinuxTaskerClient":
        """
            Returns the owning :class:`LinuxTaskerClient` instance.
        """
        return self._client_ref()

    def cifs_mount(self, share: str, mpoint: str, username: Optional[str]=None,
                   password: Optional[str]=None, domain: Optional[str]=None,
                   basis_session: Optional[SshSession]=None):
        """
            Mounts a CIFS share on the remote client.

            The credentials never go on a command line.  When a ``password`` is given, a private staging folder
            (``mkdir -m 700``, unpredictable name) is created in the remote ``/tmp``, the credentials are written to
            a credentials file in it over the standard input of ``umask 077 && cat > <file>`` (so the file is 0600),
            the share is mounted with ``-o credentials=<file>``, and the folder is removed in a ``finally``,
            whether or not the mount worked.  The commands run on an SSH exec channel (no PTY).

            :param share: UNC share to mount.
            :param mpoint: Remote mount point.
            :param username: Optional user name for the share.
            :param password: Optional password for the share.
            :param domain: Optional domain for the share.
            :param basis_session: Optional session to base operations on.

            :raises: SemanticError when the credentials are incomplete or cannot be passed to ``mount.cifs``
                     (see :func:`check_cifs_credentials`), CommandError when a command fails.
        """

        status, stdout, stderr = None, None, None

        sysctx = self.client.get_default_system_context()

        # Check the credentials before anything is changed on the remote client.
        check_cifs_credentials(username=username, password=password, domain=domain)

        session: SshSession
        with sysctx.open_session(basis_session=basis_session) as session:
            # The mount point is a path on the remote Linux client, so it follows POSIX path rules
            # whatever the platform of the controller running this code.
            mparent = posixpath.dirname(mpoint)
            if not session.directory_exists(mparent):
                errmsg = f"The parent directory '{mparent}' of the specified mount point must exist. mpoint={mpoint}"
                raise SemanticError(errmsg)

            quoted_mpoint = shlex.quote(mpoint)
            mount_cmd = f"mkdir -p {quoted_mpoint}"
            status, stdout, stderr = session.run_cmd(mount_cmd)
            if status != 0:
                errmsg = f"Error attempting to create mount point mpoint={mpoint}."
                errmsg = format_command_result(errmsg, mount_cmd, status, stdout, stderr, exp_status=0)
                raise CommandError(errmsg, status, stdout, stderr)

            if password is None:
                mnt_cmd = create_cifs_mount_command(share, mpoint)
                self._run_cifs_mount_command(session, share, mpoint, mnt_cmd)
            else:
                self._cifs_mount_with_credentials_file(session, share, mpoint, username, password, domain)

        return

    def _cifs_mount_with_credentials_file(self, session: SshSession, share: str, mpoint: str, username: Optional[str],
                                          password: str, domain: Optional[str]):
        """
            Mounts a CIFS share with a credentials file that is written over stdin into a private staging folder,
            and removes the folder afterwards.

            :param session: The open session to run the commands in.
            :param share: UNC share to mount.
            :param mpoint: Remote mount point.
            :param username: Optional user name for the share.
            :param password: The password for the share.
            :param domain: Optional domain for the share.

            :raises: CommandError when a command fails.
        """
        ipaddr = self.client.ipaddr

        staging_folder = TEMPLATE_REMOTE_STAGING_FOLDER.format(token=secrets.token_hex(16))
        credentials_file = posixpath.join(staging_folder, CIFS_CREDENTIALS_FILE_NAME)

        # 'mkdir' without '-p' fails if anything, including a symbolic link, already has the name,
        # so a folder that this command created is known to be ours.
        mkstaging_cmd = f"mkdir -m 700 {shlex.quote(staging_folder)}"
        status, stdout, stderr = session.run_cmd(mkstaging_cmd)
        if status != 0:
            errmsg = f"Error attempting to create the staging folder for the credentials of cifs share={share}."
            errmsg = format_command_result(errmsg, mkstaging_cmd, status, stdout, stderr, exp_status=0, target=ipaddr)
            raise CommandError(errmsg, status, stdout, stderr)

        try:
            credentials_content = create_cifs_credentials_content(username, password, domain=domain)

            write_cmd = f"umask 077 && cat > {shlex.quote(credentials_file)}"
            status, stdout, stderr = session.run_cmd(write_cmd, stdin=credentials_content)
            if status != 0:
                errmsg = f"Error attempting to write the credentials file for cifs share={share}."
                errmsg = format_command_result(errmsg, write_cmd, status, stdout, stderr, exp_status=0, target=ipaddr)
                raise CommandError(errmsg, status, stdout, stderr)

            mnt_cmd = create_cifs_mount_command(share, mpoint, credentials_file=credentials_file)
            self._run_cifs_mount_command(session, share, mpoint, mnt_cmd)
        finally:
            # No exception is handled here, the credentials are removed whether or not the mount worked.
            rmstaging_cmd = f"rm -fr {shlex.quote(staging_folder)}"
            session.run_cmd(rmstaging_cmd)

        return

    def _run_cifs_mount_command(self, session: SshSession, share: str, mpoint: str, mnt_cmd: str):
        """
            Runs a CIFS mount command.  The command holds no password, so it is reported as it is.

            :param session: The open session to run the command in.
            :param share: UNC share to mount.
            :param mpoint: Remote mount point.
            :param mnt_cmd: The mount command from :func:`create_cifs_mount_command`.

            :raises: CommandError when the mount fails.
        """
        status, stdout, stderr = session.run_cmd(mnt_cmd)
        if status != 0:
            ipaddr = self.client.ipaddr
            errmsg = f"Error attempting to mount cifs share={share} on mpoint={mpoint}."
            errmsg = format_command_result(errmsg, mnt_cmd, status, stdout, stderr, exp_status=0, target=ipaddr)
            raise CommandError(errmsg, status, stdout, stderr)

        return

    def nfs_mount(self, host:str, export: str, mpoint: str, basis_session: Optional[ISystemContext]=None):
        """
            Mounts an NFS export on the remote client.

            :param host: Host providing the export.
            :param export: Path to the export on the host.
            :param mpoint: Mount point on the remote machine.
            :param basis_session: Optional session to base operations on.
        """
        status, stdout, stderr = None, None, None

        sysctx = self.client.get_default_system_context()

        session: ISystemContext
        with sysctx.open_session(basis_session=basis_session) as session:

            # The mount point is a path on the remote Linux client, so it follows POSIX path rules
            # whatever the platform of the controller running this code.
            mparent = posixpath.dirname(mpoint)
            if not session.directory_exists(mparent):
                errmsg = f"The parent directory '{mparent}' of the specified mount point must exist. mpoint={mpoint}"
                raise SemanticError(errmsg)

            quoted_mpoint = shlex.quote(mpoint)
            mkdir_cmd = f"mkdir -p {quoted_mpoint}"
            status, stdout, stderr = session.run_cmd(mkdir_cmd)
            if status != 0:
                errmsg = f"Error attempting to create mount point mpoint={mpoint}."
                errmsg = format_command_result(errmsg, mkdir_cmd, status, stdout, stderr, exp_status=0)
                raise CommandError(errmsg, status, stdout, stderr)

            source = f"{host}:{export}"
            quoted_source = shlex.quote(source)
            mnt_cmd = f"mount -t nfs {quoted_source} {quoted_mpoint}"
            status, stdout, stderr = session.run_cmd(mnt_cmd)
            if status != 0:
                ipaddr = self.client.ipaddr
                errmsg = f"Error attempting to mount nfs export={export} on mpoint={mpoint}."
                errmsg = format_command_result(errmsg, mnt_cmd, status, stdout, stderr, exp_status=0, target=ipaddr)
                raise CommandError(errmsg, status, stdout, stderr)

        return

    def system_logger(self, msg: str, basis_session: Optional[ISystemContext]=None):
        """
            Writes a message to the system log on the remote host.

            :param msg: Message text to log.
            :param basis_session: Optional session to base operations on.
        """
        
        status, stdout, stderr = None, None, None

        sysctx = self.client.get_default_system_context()

        session: ISystemContext
        with sysctx.open_session(basis_session=basis_session) as session:
            quoted_msg = shlex.quote(msg)
            command = f"sudo logger {quoted_msg}"
            status, stdout, stderr = session.run_cmd(command)
            if status != 0:
                ipaddr = self.client.ipaddr
                errmsg = f"Error attempting to log a message."
                errmsg = format_command_result(errmsg, command, status, stdout, stderr, exp_status=0, target=ipaddr)
                raise CommandError(errmsg, status, stdout, stderr)

        return

    def umount(self, mpoint: str, flags:str="", basis_session: Optional[ISystemContext]=None):
        """
            Unmounts a filesystem from the specified mount point.

            :param mpoint: Mount point to unmount.
            :param flags: Optional flags passed to the unmount command.
            :param basis_session: Optional session to base operations on.
        """
        status, stdout, stderr = None, None, None

        sysctx = self.client.get_default_system_context()

        session: ISystemContext
        with sysctx.open_session(basis_session=basis_session) as session:

            parts = ["umount"]
            if flags is not None and len(flags) > 0:
                flag_parts = shlex.split(flags)
                parts.extend(flag_parts)
            parts.append(mpoint)

            quoted_parts = [shlex.quote(part) for part in parts]
            mnt_cmd = " ".join(quoted_parts)
            status, stdout, stderr = session.run_cmd(mnt_cmd)
            if status != 0:
                errmsg = f"Error attempting to unmount mpoint={mpoint}."
                errmsg = format_command_result(errmsg, mnt_cmd, status, stdout, stderr, exp_status=0)
                raise CommandError(errmsg, status, stdout, stderr)

        return
