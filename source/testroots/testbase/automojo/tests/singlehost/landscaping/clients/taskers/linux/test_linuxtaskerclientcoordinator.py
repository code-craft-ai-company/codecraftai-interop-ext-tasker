"""
    Regression tests for :meth:`LinuxTaskerClientCoordinator.create_ssh_agent`: like the landscaping client
    coordinators (MYT-753 pattern), it attaches an initialized :class:`SshProtocolExtension` that honours the
    ``jump`` configuration and the host key checking options of the device and of the landscape-wide
    ``apod.environment`` defaults.  Without them a landscape that opts out of host key checking for lab hosts
    could not reach a tasker client, because interop rejects unknown host keys by default (MYT-215, D2).

    The coordinator is built with ``object.__new__``; the SSH extension is replaced by a recording stand-in, so
    no connection is made.
"""

from typing import Any, Dict, Optional

import ccai.testbase as testbase

import ccai.landscaping.clients.taskers.linux.linuxtaskerclientcoordinator as coordinator_module
from ccai.landscaping.clients.taskers.linux.linuxtaskerclientcoordinator import LinuxTaskerClientCoordinator


class _RecordingSshExtension:
    """
        A stand-in for the :class:`SshProtocolExtension` that records how it was created and initialized.
    """

    def __init__(self, host: str, primary_credential: Any, **kwargs) -> None:
        self.host = host
        self.primary_credential = primary_credential
        self.kwargs = kwargs
        self.initialize_args = None
        return

    def initialize(self, *args, **kwargs) -> None:
        self.initialize_args = args
        return


class _FakeConfigurationLayer:

    def __init__(self, host_key_defaults: Optional[dict]) -> None:
        self._host_key_defaults = dict(host_key_defaults or {})
        return

    def get_host_key_defaults(self) -> Dict[str, Any]:
        return dict(self._host_key_defaults)


class _FakeLandscape:

    def __init__(self, host_key_defaults: Optional[dict] = None) -> None:
        self.layer_configuration = _FakeConfigurationLayer(host_key_defaults)
        return


class _FakeDevice:

    def __init__(self) -> None:
        self.attached_extensions: Dict[str, Any] = {}
        return

    def attach_extension(self, ext_type: str, extension: Any) -> None:
        self.attached_extensions[ext_type] = extension
        return


def _create_ssh_agent(device_info: dict, host_key_defaults: Optional[dict] = None):
    coordinator = object.__new__(LinuxTaskerClientCoordinator)
    lscape = _FakeLandscape(host_key_defaults)
    coordinator._lscape_ref = lambda: lscape

    device = _FakeDevice()

    original_extension_type = coordinator_module.SshProtocolExtension
    coordinator_module.SshProtocolExtension = _RecordingSshExtension
    try:
        coordinator.create_ssh_agent(device, device_info, device_info["host"], object(), users=None, port=2222,
                                     pty_params=None)
    finally:
        coordinator_module.SshProtocolExtension = original_extension_type

    rtnval = (coordinator, device, device.attached_extensions["network/ssh"])
    return rtnval


def test_tasker_coordinator_attaches_an_initialized_extension_that_has_the_jump():
    device_info = {"host": "tasker-1", "jump": "jump-host"}

    coordinator, device, ssh_ext = _create_ssh_agent(device_info)

    testbase.assert_true(isinstance(ssh_ext, _RecordingSshExtension))
    testbase.assert_equal(ssh_ext.host, "tasker-1")
    testbase.assert_equal(ssh_ext.kwargs["jump"], "jump-host")
    testbase.assert_equal(ssh_ext.kwargs["port"], 2222)

    testbase.assert_true(ssh_ext.initialize_args is not None)
    coord_ref, device_ref, extid, location, configinfo = ssh_ext.initialize_args
    testbase.assert_true(coord_ref() is coordinator)
    testbase.assert_true(device_ref() is device)
    testbase.assert_equal(extid, "tasker-1")
    testbase.assert_equal(location, "tasker-1")
    testbase.assert_true(configinfo is device_info)
    return


def test_tasker_coordinator_checks_host_keys_unless_the_configuration_opts_out():
    _, _, default_ext = _create_ssh_agent({"host": "tasker-1"})
    testbase.assert_equal(default_ext.kwargs["verify_host_keys"], True)
    testbase.assert_equal(default_ext.kwargs["known_hosts_path"], None)

    _, _, lab_ext = _create_ssh_agent({"host": "tasker-2", "verify_host_keys": False})
    testbase.assert_equal(lab_ext.kwargs["verify_host_keys"], False)
    return


def test_tasker_coordinator_applies_the_landscape_wide_host_key_default():
    lab_defaults = {"verify_host_keys": False, "known_hosts_path": "/lab/known_hosts"}

    _, _, default_ext = _create_ssh_agent({"host": "tasker-1"}, host_key_defaults=lab_defaults)
    testbase.assert_equal(default_ext.kwargs["verify_host_keys"], False)
    testbase.assert_equal(default_ext.kwargs["known_hosts_path"], "/lab/known_hosts")

    _, _, strict_ext = _create_ssh_agent({"host": "tasker-2", "verify_host_keys": True}, host_key_defaults=lab_defaults)
    testbase.assert_equal(strict_ext.kwargs["verify_host_keys"], True)
    return
