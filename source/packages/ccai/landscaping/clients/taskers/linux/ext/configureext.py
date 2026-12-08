"""
    .. module:: configureext
    :platform: Darwin, Linux, Unix, Windows
    :synopsis: Module containing the configureext functionality.

    .. moduleauthor:: Myron Walker <myron.walker@gmail.com>
"""

__author__ = "Myron Walker"
__copyright__ = "Copyright 2025, Code Craft AI LLC"
__credits__ = []


from typing import Any, Dict, List, Optional, TYPE_CHECKING

import os
import posixpath
import re
import shlex
import shutil
import tempfile
import weakref

from ccai.errors.exceptions import CommandError, ConfigurationError, SemanticError

from ccai.credentials.sshcredential import SshCredential
from ccai.xmodules.xformatting import format_command_result

from ccai.landscaping.clients.clientsourcepackager import ClientSourcePackager
from ccai.landscaping.clients.linux.ext.configureext import sudo_config_file_for_user
from ccai.interop.protocols.ssh.sshsession import SshSession

import ccai.interop.protocols.tasker.taskerservice as tasker_service
from ccai.interop.protocols.tasker.taskerprotocol import TaskerTlsMaterial

if TYPE_CHECKING:
    from ccai.landscaping.clients.taskers.linux.linuxtaskerclient import LinuxTaskerClient


TEMPLATE_FILE_SUDO_CONFIG = "/etc/sudoers.d/77-automation-{username}"

# usermod(8) exit status 6: "specified user or group doesn't exist" (the 'sudo' group is absent on RHEL-family hosts).
USERMOD_STATUS_NO_SUCH_USER_OR_GROUP = 6

DIR_TASKER_SERVICE = os.path.dirname(tasker_service.__file__)

FILE_TASKER_SERVICE_BIN = os.path.join(DIR_TASKER_SERVICE, "linux", "taskerservice")

FILE_TASKER_SERVICE_SVC_TEMPLATE = os.path.join(DIR_TASKER_SERVICE, "linux", "tasker-service.template")

DIR_TASKER_OPT = "/opt/tasker"

# The names the operator-supplied mutual-TLS files of a tasker node are deployed under in DIR_TASKER_OPT.
FILENAME_TASKER_TLS_CERT = "tasker-tls-cert.pem"
FILENAME_TASKER_TLS_KEY = "tasker-tls-key.pem"
FILENAME_TASKER_TLS_CA = "tasker-tls-ca.pem"

TASKER_TLS_CONFIG_KEYS = ("TlsCertFile", "TlsKeyFile", "TlsCaCerts")

# DEPRECATED (kept for compatibility with 1.5.0): replaces the password in a command line built by the
# deprecated :func:`create_sudo_stdin_command` for reporting.
REDACTED_PASSWORD = "***"

# The user names accepted for the sudoers entry written by 'enabled_no_password_sudo'.
REGEX_SUDO_USERNAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*[$]?$")


def create_sudo_stdin_command(sudo_password: str, command: str, *, redact_password: bool = False) -> str:
    """
        Builds a command line that runs ``command`` with ``sudo -S``, feeding the password to sudo through a
        pipe.  The password is quoted so the remote shell passes it as one literal argument.

        .. deprecated:: 1.6.0
            This puts the password on the command line, where it shows in the remote process list and in
            command logging.  Use :func:`create_sudo_command_for_stdin` and pass the password with
            ``run_cmd(..., stdin=create_sudo_stdin_input(password))`` instead.

        :param sudo_password: The sudo password.
        :param command: The command line to run with sudo; its arguments must already be quoted.
        :param redact_password: Build the command with the password replaced by ``***``, for reporting.

        :returns: The command line.
    """

    password = REDACTED_PASSWORD if redact_password else sudo_password

    cmdline = f"printf '%s\\n' {shlex.quote(password)} | sudo -S {command}"

    return cmdline


def create_sudo_command_for_stdin(command: str) -> str:
    """
        Builds a command line that runs ``command`` with ``sudo -S``, which reads the password from the
        command's standard input.  Pass the password with ``run_cmd(..., stdin=create_sudo_stdin_input(password))``;
        it is never part of the command line, so it does not show in the remote process list, logs or errors.
        The empty prompt (``-p ''``) keeps sudo's password prompt out of stderr.

        :param command: The command line to run with sudo; its arguments must already be quoted.

        :returns: The command line.
    """

    cmdline = f"sudo -S -p '' {command}"

    return cmdline


def create_sudo_stdin_input(sudo_password: str) -> str:
    """
        Creates the standard input for a command built with :func:`create_sudo_command_for_stdin`: the password
        followed by the newline ``sudo -S`` reads up to.

        :param sudo_password: The sudo password.

        :returns: The text for the ``stdin`` parameter of ``run_cmd``.
    """

    rtnval = sudo_password + "\n"

    return rtnval


class ConfigureExt:
    """
        Extension that configures a Linux client for automation.
    """

    REQUIRED_SYSTEM_PACKAGES = [
        'build-essential',
        'python3-dev',
        'zip'
    ]

    def __init__(self, client: "LinuxTaskerClient"):
        """
            Creates a :class:`ConfigureExt` instance bound to a client.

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


    def configure_tasker_service(self, remote_source_root: str, sudo_username: Optional[str] = None, sudo_password: Optional[str] = None,
                                 config: Optional[Dict[str, Dict[str, str]]] = None, basis_session: Optional[SshSession] = None,
                                 *, tls_credential: Optional[Any] = None, tls_certfile: Optional[str] = None,
                                 tls_keyfile: Optional[str] = None, tls_ca_certs: Optional[str] = None):
        """
            Installs and configures the tasker service on the remote client.

            The tasker daemon only serves mutual TLS.  Pass the node's operator-supplied certificate, private key
            and the CA bundle that signed the controller's client certificate, either as a landscape credential
            entry (``tls_credential`` with ``certfile``, ``keyfile`` and ``ca_certs``, for example a ``mutual-tls``
            credential, codecraftai-credentials 1.4.0 ``MutualTlsCredential``) or as the local file paths
            ``tls_certfile``, ``tls_keyfile`` and ``tls_ca_certs``.  The files are deployed to /opt/tasker and the
            'TlsCertFile', 'TlsKeyFile' and 'TlsCaCerts' settings are written to tasker.conf.  No certificate or
            CA is created.  Without TLS material, ``config`` must already carry the three settings.

            :param remote_source_root: Path on the remote host where the source is deployed.
            :param sudo_username: Optional sudo user name to run commands as.
            :param sudo_password: Optional sudo user password.
            :param config: Optional dictionary of configuration values to write.
            :param basis_session: Optional existing session to use for operations.
            :param tls_credential: Credential entry with the node's mutual-TLS material.
            :param tls_certfile: Local path of the node's PEM certificate.
            :param tls_keyfile: Local path of the node's PEM private key.
            :param tls_ca_certs: Local path of the PEM CA bundle used to verify the controller's certificate.

            :raises ConfigurationError: When no complete TLS material is given and ``config`` does not carry the
                                        TLS settings, or a TLS file does not exist.
        """

        client = self.client

        if tls_credential is not None:
            tls_material = TaskerTlsMaterial.from_credential(tls_credential)
        else:
            tls_material = TaskerTlsMaterial.create(certfile=tls_certfile, keyfile=tls_keyfile, ca_certs=tls_ca_certs,
                                                    source="configure_tasker_service")

        optfolder_files = None
        if tls_material is not None:
            optfolder_files = {}

            config = {sec_name: dict(sec_info) for sec_name, sec_info in (config or {}).items()}
            default_sect = config.setdefault("DEFAULT", {})

            for local_file, dest_name, cfg_key in [(tls_material.certfile, FILENAME_TASKER_TLS_CERT, "TlsCertFile"),
                                                   (tls_material.keyfile, FILENAME_TASKER_TLS_KEY, "TlsKeyFile"),
                                                   (tls_material.ca_certs, FILENAME_TASKER_TLS_CA, "TlsCaCerts")]:
                if not os.path.isfile(local_file):
                    errmsg = f"The tasker TLS file for '{cfg_key}' does not exist. file={local_file}"
                    raise ConfigurationError(errmsg)

                optfolder_files[local_file] = dest_name
                default_sect[cfg_key] = posixpath.join(DIR_TASKER_OPT, dest_name)
        else:
            default_sect = {}
            if config is not None and "DEFAULT" in config:
                default_sect = config["DEFAULT"]

            missing_keys = [key for key in TASKER_TLS_CONFIG_KEYS if key not in default_sect]
            if len(missing_keys) > 0:
                errmsg_lines = [
                    "The tasker daemon only starts with mutual-TLS client authentication configured.",
                    "Pass the node's operator-supplied TLS material ('tls_credential', or 'tls_certfile', 'tls_keyfile'",
                    f"and 'tls_ca_certs'), or the {list(TASKER_TLS_CONFIG_KEYS)} settings in the 'DEFAULT' section of 'config'.",
                    f"MISSING: {missing_keys}",
                ]
                errmsg = os.linesep.join(errmsg_lines)
                raise ConfigurationError(errmsg)

        if sudo_username is None:
            sshcred: SshCredential = client.get_credentials_by_category("ssh")[0]

            sudo_username = sshcred.username
        
        with client.ssh.open_session(basis_session=basis_session) as session:

            status, stdout, stderr = session.run_cmd('echo "$HOME"')
            if status != 0:
                errmsg = "Unable to obtain remote home directory for client."
                raise Exception(errmsg)

            remote_home = stdout.strip().rstrip(os.sep)

            remote_source_root = remote_source_root.strip()
            if remote_source_root.startswith("~"):
                remote_source_root = remote_source_root.replace("~", remote_home)

            tasker_server_bin_rmt = posixpath.join(remote_source_root, ".venv/bin/taskerservice")
            tasker_server_packages_rmt = posixpath.join(remote_source_root, "source", "packages")

            session.file_push(FILE_TASKER_SERVICE_BIN, tasker_server_bin_rmt)

            chmod_cmd = f"chmod +x {tasker_server_bin_rmt}"
            status, stdout, stderr = session.run_cmd(chmod_cmd)
            if status != 0:
                errmsg = format_command_result(f"Unable to make file='{tasker_server_bin_rmt}' executable",
                                            chmod_cmd, status, stdout, stderr, target=client.ipaddr)
                raise CommandError(errmsg, status, stdout, stderr)

            # If we were able to install the `taserserver` binary, then setup the service to automatically
            # run via systemd

            tasker_server_cfg_fill_dict = {
                "username": sudo_username,
                "group": sudo_username,
                "tasker-binary": tasker_server_bin_rmt,
                "tasker-packages": tasker_server_packages_rmt
            }

            ts_cfg_template_content = None
            with open(FILE_TASKER_SERVICE_SVC_TEMPLATE, 'r') as tscfg:
                ts_cfg_template_content = tscfg.read()

            tasker_server_cfg_content = ts_cfg_template_content.format(**tasker_server_cfg_fill_dict)

            config_content = None
            if config is not None:
                config_content_lines = [
                    "",
                ]

                sec_info: dict
                for sec_name, sec_info in config.items():
                    config_content_lines.append(f"[{sec_name}]")
                    
                    for key, val in sec_info.items():
                        config_content_lines.append(f"{key} = {val}")

                    config_content_lines.append("")

                config_content = os.linesep.join(config_content_lines)

            # The unit and the runtime configuration are staged in a private directory (MYT-270).
            local_staging_dir = tempfile.mkdtemp(prefix="tasker-service-")
            try:
                tasker_server_cfg_local = os.path.join(local_staging_dir, "tasker.service")
                with open(tasker_server_cfg_local, 'w+') as tscf:
                    tscf.write(tasker_server_cfg_content)

                runtime_config_file = None
                if config_content is not None:
                    runtime_config_file = os.path.join(local_staging_dir, "tasker.conf")

                    with open(runtime_config_file, 'w+') as ccf:
                        ccf.write(config_content)

                self.install_systemd_service("tasker", sudo_username, tasker_server_cfg_local, pidfolder=f"/var/run/tasker",
                                             optfolder=DIR_TASKER_OPT, runtime_config_file=runtime_config_file,
                                             basis_session=session, optfolder_files=optfolder_files)
            finally:
                shutil.rmtree(local_staging_dir, ignore_errors=True)

        return


    def deploy_source_package(self, source_root: str, package_name: str, remote_source_root: str, cache_dir: Optional[str] = None,
                              force_repackage: Optional[bool]=False, force_deploy: Optional[bool]=False, basis_session: Optional[SshSession] = None):
        """
            Packages and deploys a source archive to the remote client.

            :param source_root: Local path to the source root directory.
            :param package_name: Name of the package archive to create/deploy.
            :param remote_source_root: Remote directory where the source is deployed.
            :param cache_dir: Directory used to store cached packages.
            :param force_repackage: Recreate the package even if it exists.
            :param force_deploy: Force the deployment even if already installed.
            :param basis_session: Optional session to base operations on.
        """

        client = self.client

        if cache_dir is None:
            cache_dir = os.path.join(source_root, ".cache")
        
        packager = ClientSourcePackager(source_root, cache_dir)

        skip_if_exists = not force_repackage

        packager.create_zip_package(package_name, skip_if_exists=skip_if_exists)

        source_env = packager.get_environment()

        with client.ssh.open_session(basis_session=basis_session) as session:

            python_version = self.get_python_version(basis_session=session)
            python_path_list = [
                f"{remote_source_root}/source/packages",
                f"{remote_source_root}/source/testroots/testplus",
                f"{remote_source_root}/.venv/lib/{python_version}/site-packages"
            ]
            python_path = ":".join(python_path_list)
        
            install_env = source_env.copy()
            install_env["PYTHON_VERSION"] = python_version
            install_env["PYTHONPATH"] = python_path

            packager.deploy_zip_package_via_ssh(session, package_name, install_env, remote_source_root, force_update=force_deploy)

        return


    def enabled_no_password_sudo(self, sudo_username: Optional[str] = None, sudo_password: Optional[str] = None,
                                 basis_session: Optional[SshSession] = None):
        """
            Enables passwordless sudo for a given user on the remote machine.

            The password is written to the standard input of ``sudo -S`` (MYT-007), so it is never part of a
            command line, a log or an error.  The commands run on a non-interactive session without a PTY, which
            gives each command its own exec channel and standard input.

            :param sudo_username: User name that should be granted sudo access.
            :param sudo_password: Password for the sudo user, required when ``sudo_username`` is given.
            :param basis_session: Optional session to base operations on.

            :raises SemanticError: When ``sudo_username`` is given without ``sudo_password``.
            :raises ConfigurationError: When the SSH credential has no password or the user name is not valid.
        """
        
        client = self.client

        if sudo_username is None:
            sshcred: SshCredential = client.get_credentials_by_category("ssh")[0]

            sudo_username = sshcred.username
            sudo_password = sshcred.password

            if sudo_password is None:
                errmsg = (f"The SSH credential for user '{sudo_username}' has no password, enabling passwordless sudo "
                          "requires the user's sudo password.")
                raise ConfigurationError(errmsg)

        elif sudo_password is None:
            errmsg = "The 'sudo_password' parameter is required when 'sudo_username' is given."
            raise SemanticError(errmsg)

        if REGEX_SUDO_USERNAME.match(sudo_username) is None:
            errmsg = f"The sudo user name {sudo_username!r} is not a valid user name for a sudoers entry."
            raise ConfigurationError(errmsg)

        # The drop-in is named so that sudo reads it, also for user names with '.' or '~' (MYT-864)
        user_cfg_file = sudo_config_file_for_user(sudo_username)
        quoted_cfg_file = shlex.quote(user_cfg_file)

        sudo_stdin = create_sudo_stdin_input(sudo_password)

        # 'stdin' needs a non-interactive session without a PTY: each command then runs on its own exec channel.
        with client.ssh.open_session(basis_session=basis_session, interactive=False, pty_params=None) as session:

            file_exists_script = f"[[ -f {quoted_cfg_file} ]] && echo 0 || echo 1"
            sudo_file_exists_cmd = create_sudo_command_for_stdin(f"bash -c {shlex.quote(file_exists_script)}")
            status, stdout, stderr = session.run_cmd(sudo_file_exists_cmd, stdin=sudo_stdin)
            if status != 0 or stdout.strip() not in ["0", "1"]:
                errmsg = format_command_result(f"Error while checking for the sudo config of user `{sudo_username}`.",
                                               sudo_file_exists_cmd, status, stdout, stderr, exp_status=[0], target=client.ipaddr)
                raise CommandError(errmsg, status, stdout, stderr)

            if stdout.strip() == "1":

                sudo_grp_cmd = create_sudo_command_for_stdin(f"usermod -aG sudo {shlex.quote(sudo_username)}")
                status, stdout, stderr = session.run_cmd(sudo_grp_cmd, stdin=sudo_stdin)
                if status == USERMOD_STATUS_NO_SUCH_USER_OR_GROUP:
                    # RHEL, Fedora, SUSE and Arch have no 'sudo' group; their administrators group is 'wheel'.
                    sudo_grp_cmd = create_sudo_command_for_stdin(f"usermod -aG wheel {shlex.quote(sudo_username)}")
                    status, stdout, stderr = session.run_cmd(sudo_grp_cmd, stdin=sudo_stdin)
                if status != 0:
                    errmsg = format_command_result(f"Error while attempting to add `{sudo_username}` to the 'sudo' (or 'wheel') user group.",
                                                sudo_grp_cmd, status, stdout, stderr, exp_status=[0], target=client.ipaddr)
                    raise CommandError(errmsg, status, stdout, stderr)

                sudoers_line = f"{sudo_username} ALL=(ALL) NOPASSWD: ALL"
                sudo_user_cfg_script = f"echo {shlex.quote(sudoers_line)} | EDITOR='tee -a' visudo -f {quoted_cfg_file}"
                sudo_user_cfg_cmd = create_sudo_command_for_stdin(f"bash -c {shlex.quote(sudo_user_cfg_script)}")
                status, stdout, stderr = session.run_cmd(sudo_user_cfg_cmd, stdin=sudo_stdin)
                if status != 0:
                    errmsg = format_command_result(f"Error while installing sudo config for user `{sudo_username}`.",
                                                sudo_user_cfg_cmd, status, stdout, stderr, exp_status=[0], target=client.ipaddr)
                    raise CommandError(errmsg, status, stdout, stderr)
        
        return
    

    def get_python_version(self, basis_session: Optional[SshSession] = None):
        """
            Queries the remote machine for its Python version string.

            :param basis_session: Optional session to base operations on.

            :returns: The ``major.minor`` version string.
        """

        client = self.client

        python_version = None

        with client.ssh.open_session(basis_session=basis_session) as session:

            getpyver_cmd = "python3 -c \"import platform; print('python{}.{}'.format(*platform.python_version_tuple()[:2]))\""
            status, stdout, stderr = session.run_cmd(getpyver_cmd)
            if status != 0:
                errmsg = format_command_result(f"Error while attempting to get the python version from the remote machine.",
                                            getpyver_cmd, status, stdout, stderr, exp_status=[0], target=client.ipaddr)
                raise CommandError(errmsg, status, stdout, stderr)

            python_version = stdout.strip()

        return python_version


    def install_required_system_packages(self, basis_session: Optional[SshSession] = None):
        """
            Installs packages required for the automation environment.

            :param basis_session: Optional session to base operations on.
        """

        self.system_packages_install(self.REQUIRED_SYSTEM_PACKAGES, basis_session=basis_session)

        return


    def install_systemd_service(self, svcname: str, svcuser: str, source_svc_config_file: str, pidfolder: Optional[str] =  None,
                                optfolder: Optional[str] =  None, runtime_config_file: Optional[str] = None, basis_session: Optional[SshSession] = None,
                                optfolder_files: Optional[Dict[str, str]] = None):
        """
            Installs and enables a systemd service on the remote machine.

            :param svcname: The service name to install.
            :param svcuser: The user that owns the service.
            :param source_svc_config_file: Path to the local service configuration file.
            :param pidfolder: Optional pid directory path.
            :param optfolder: Optional opt directory path.
            :param runtime_config_file: Optional runtime configuration file to deploy.
            :param basis_session: Optional session to base operations on.
            :param optfolder_files: Optional map of local file paths to file names, deployed to ``optfolder`` and
                                    made readable by their owner only (for example TLS key material).
        """

        client = self.client

        final_dest_svc_config_file = f"/etc/systemd/system/{svcname}.service"

        with client.ssh.open_session(basis_session=basis_session) as session:

            if optfolder is not None:
                mkdir_cmd = f"sudo mkdir -p {optfolder}"
                status, stdout, stderr = session.run_cmd(mkdir_cmd)
                if status != 0:
                    errmsg = format_command_result(f"Error while attempting to create the opt folder for `{svcname}`.",
                                                mkdir_cmd, status, stdout, stderr, exp_status=[0], target=client.ipaddr)
                    raise CommandError(errmsg, status, stdout, stderr)

                chown_cmd = f"sudo chown {svcuser}:{svcuser} {optfolder}"
                status, stdout, stderr = session.run_cmd(chown_cmd)
                if status != 0:
                    errmsg = format_command_result(f"Error while attempting to change the ownership of the opt folder for `{svcname}`.",
                                                chown_cmd, status, stdout, stderr, exp_status=[0], target=client.ipaddr)
                    raise CommandError(errmsg, status, stdout, stderr)
                
                if runtime_config_file is not None:

                    dest_base_name = os.path.basename(runtime_config_file)
                    dest_runtime_config_file = posixpath.join(optfolder, dest_base_name)

                    session.file_push(runtime_config_file, dest_runtime_config_file)

                if optfolder_files is not None:
                    for local_file, dest_name in optfolder_files.items():
                        dest_file = posixpath.join(optfolder, dest_name)

                        session.file_push(local_file, dest_file)

                        chmod_cmd = f"chmod 600 {shlex.quote(dest_file)}"
                        status, stdout, stderr = session.run_cmd(chmod_cmd)
                        if status != 0:
                            errmsg = format_command_result(f"Error while attempting to restrict the permissions of `{dest_file}`.",
                                                        chmod_cmd, status, stdout, stderr, exp_status=[0], target=client.ipaddr)
                            raise CommandError(errmsg, status, stdout, stderr)

            if pidfolder is not None:
                mkdir_cmd = f"sudo mkdir -p {pidfolder}"
                status, stdout, stderr = session.run_cmd(mkdir_cmd)
                if status != 0:
                    errmsg = format_command_result(f"Error while attempting to create the pid folder for `{svcname}`.",
                                                mkdir_cmd, status, stdout, stderr, exp_status=[0], target=client.ipaddr)
                    raise CommandError(errmsg, status, stdout, stderr)

                chown_cmd = f"sudo chown {svcuser}:{svcuser} {pidfolder}"
                status, stdout, stderr = session.run_cmd(chown_cmd)
                if status != 0:
                    errmsg = format_command_result(f"Error while attempting to change the ownership of pid folder for `{svcname}`.",
                                                chown_cmd, status, stdout, stderr, exp_status=[0], target=client.ipaddr)
                    raise CommandError(errmsg, status, stdout, stderr)

            stop_svc_cmd = f"sudo systemctl stop {svcname}"
            session.run_cmd(stop_svc_cmd)

            rm_svc_cfg_cmd = f"sudo rm -f {final_dest_svc_config_file}"
            status, stdout, stderr = session.run_cmd(rm_svc_cfg_cmd)
            if status != 0:
                errmsg = format_command_result(f"Error while attempting to remove the config file for `{svcname}` service.",
                                            rm_svc_cfg_cmd, status, stdout, stderr, exp_status=[0], target=client.ipaddr)
                raise CommandError(errmsg, status, stdout, stderr)

            # Stage the unit in a private directory created by 'mktemp -d', not at a fixed path in the shared
            # /tmp, and install it owned by root with mode 644 in one step (MYT-295).
            mktemp_cmd = "mktemp -d"
            status, stdout, stderr = session.run_cmd(mktemp_cmd)
            staging_dir = stdout.strip()
            if status != 0 or not staging_dir.startswith("/"):
                errmsg = format_command_result(f"Error while attempting to create a staging folder for the `{svcname}` service config file.",
                                            mktemp_cmd, status, stdout, stderr, exp_status=[0], target=client.ipaddr)
                raise CommandError(errmsg, status, stdout, stderr)

            staged_svc_config_file = posixpath.join(staging_dir, f"{svcname}.service")

            try:
                session.file_push(source_svc_config_file, staged_svc_config_file)

                enable_svc_cmd = f"sudo install -o root -g root -m 644 {shlex.quote(staged_svc_config_file)} {final_dest_svc_config_file}"
                status, stdout, stderr = session.run_cmd(enable_svc_cmd)
                if status != 0:
                    errmsg = format_command_result(f"Error while attempting to install `{svcname}` service config file.",
                                                enable_svc_cmd, status, stdout, stderr, exp_status=[0], target=client.ipaddr)
                    raise CommandError(errmsg, status, stdout, stderr)
            finally:
                rm_staging_cmd = f"rm -rf {shlex.quote(staging_dir)}"
                session.run_cmd(rm_staging_cmd)

            daemon_reload_cmd = f"sudo systemctl daemon-reload"
            status, stdout, stderr = session.run_cmd(daemon_reload_cmd)
            if status != 0:
                errmsg = format_command_result(f"Error while attempting to reload systemclt daemon.",
                                            daemon_reload_cmd, status, stdout, stderr, exp_status=[0], target=client.ipaddr)
                raise CommandError(errmsg, status, stdout, stderr)

            start_svc_cmd = f"sudo systemctl enable {svcname}"
            status, stdout, stderr = session.run_cmd(start_svc_cmd)
            if status != 0:
                errmsg = format_command_result(f"Error while attempting to start `{svcname}` service.",
                                            start_svc_cmd, status, stdout, stderr, exp_status=[0], target=client.ipaddr)
                raise CommandError(errmsg, status, stdout, stderr)

            if not self.is_service_running(svcname, basis_session=session):

                start_svc_cmd = f"sudo systemctl start {svcname}"
                status, stdout, stderr = session.run_cmd(start_svc_cmd)
                if status != 0:
                    errmsg = format_command_result(f"Error while attempting to start `{svcname}` service.",
                                                start_svc_cmd, status, stdout, stderr, exp_status=[0], target=client.ipaddr)
                    raise CommandError(errmsg, status, stdout, stderr)

        return
    

    def is_service_running(self, svcname: str, basis_session: Optional[SshSession] = None):
        """
            Checks if a systemd service is running on the remote machine.

            :param svcname: Name of the service to query.
            :param basis_session: Optional session to base operations on.

            :returns: ``True`` if the service is running, otherwise ``False``.
        """

        client = self.client

        svc_running = False

        with client.ssh.open_session(basis_session=basis_session) as session:
            chk_svc_running_cmd = f"systemctl is-active --quiet {svcname} && echo $?"
            status, stdout, stderr = session.run_cmd(chk_svc_running_cmd)
            if status != 0:
                if stderr != "":
                    errmsg = format_command_result(f"Error while checking if `{svcname}` service is running.",
                                                   chk_svc_running_cmd, status, stdout, stderr, exp_status=[0], target=client.ipaddr)
                    raise CommandError(errmsg, status, stdout, stderr)
                else:
                    svc_running = False
            else:
                svc_running = True

        return svc_running
    

    def system_packages_install(self, packages_to_install: List[str], basis_session: Optional[SshSession] = None):
        """
            Installs a list of system packages on the remote host.

            :param packages_to_install: List of package names to install.
            :param basis_session: Optional session to base operations on.
        """

        client = self.client

        with client.ssh.open_session(basis_session=basis_session) as session:

            for package in packages_to_install:
                ensure_cmd = f"apt list --installed | grep -E '^[{package[0]}]{package[1:]}/[a-z]+'"
                status, stdout, stderr = session.run_cmd(ensure_cmd)
                if status != 0:
                    # If the 'zip' package is not found, install it.
                    install_cmd = f"sudo DEBIAN_FRONTEND=noninteractive apt -yq install {package}"
                    status, stdout, stderr = session.run_cmd(install_cmd)
                    if status != 0:
                        errmsg = format_command_result(f"Error while attempting to install the `{package}` system package.",
                                                    install_cmd, status, stdout, stderr, exp_status=[0], target=client.ipaddr)
                        raise CommandError(errmsg, status, stdout, stderr)

        return


    def system_packages_update(self, basis_session: Optional[SshSession] = None):
        """
            Updates the system package index on the remote client using apt.

            :param basis_session: Optional existing SSH session to reuse.
        """

        client = self.client

        with client.ssh.open_session(basis_session=basis_session) as session:

            apt_update_cmd = f"sudo apt update"
            status, stdout, stderr = session.run_cmd(apt_update_cmd)
            if status != 0:
                errmsg = format_command_result("Error attempting to the apt package list.",
                                            apt_update_cmd, status, stdout, stderr, exp_status=[0], target=client.ipaddr)
                raise CommandError(errmsg, status, stdout, stderr)
            
        return
