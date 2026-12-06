import os
import subprocess
import sys
import tempfile
import argparse

import ccai.testbase as testbase
from ccai.errors.exceptions import SkipError
from ccai.testbase.mocking import create_module_patch, create_class_patch

from ccai.interop.protocols.tasker import taskerdaemon


def _setup_temp_server_paths():
    """Create a temp directory and patch daemon class paths."""
    tmpdir = tempfile.mkdtemp(prefix="tdtest_")
    logdir = os.path.join(tmpdir, "logs")
    cfg = os.path.join(tmpdir, "tasker.conf")
    pidfile = os.path.join(tmpdir, "tasker.pid")
    with open(cfg, "w"):
        pass

    orig_logdir = taskerdaemon.TaskerServerDaemon.SERVER_LOGDIR
    orig_pidfile = taskerdaemon.TaskerServerDaemon.SERVER_PID_FILE
    orig_cfg = taskerdaemon.TaskerServerDaemon.SERVER_CONFIG_PATH

    taskerdaemon.TaskerServerDaemon.SERVER_LOGDIR = logdir
    taskerdaemon.TaskerServerDaemon.SERVER_PID_FILE = pidfile
    taskerdaemon.TaskerServerDaemon.SERVER_CONFIG_PATH = cfg

    return tmpdir, (orig_logdir, orig_pidfile, orig_cfg)


def _restore_server_paths(paths):
    taskerdaemon.TaskerServerDaemon.SERVER_LOGDIR = paths[0]
    taskerdaemon.TaskerServerDaemon.SERVER_PID_FILE = paths[1]
    taskerdaemon.TaskerServerDaemon.SERVER_CONFIG_PATH = paths[2]
    return


def test_write_trace_appends_lines():
    tmpdir = tempfile.mkdtemp(prefix="wtrace_")
    logfile = os.path.join(tmpdir, "trace.log")

    taskerdaemon.write_trace(logfile, "alpha")
    taskerdaemon.write_trace(logfile, "beta")

    with open(logfile, "r") as tf:
        lines = [ln.strip() for ln in tf.readlines()]

    testbase.assert_equal(lines, ["alpha", "beta"])
    return


def test_process_exists_true_and_false():
    tmpdir, orig = _setup_temp_server_paths()
    try:
        daemon = taskerdaemon.TaskerServerDaemon()
        with create_module_patch(taskerdaemon.os, "kill") as mock_kill:
            mock_kill.configure(return_value=None)
            testbase.assert_equal(daemon.process_exists(1), True)

        def raise_oserror(pid, sig):
            raise OSError()

        with create_module_patch(taskerdaemon.os, "kill") as mock_kill:
            mock_kill.configure(side_effect=raise_oserror)
            testbase.assert_equal(daemon.process_exists(2), False)
    finally:
        _restore_server_paths(orig)
    return


def test_remove_pidfile_deletes_existing_file():
    tmpdir, orig = _setup_temp_server_paths()
    try:
        daemon = taskerdaemon.TaskerServerDaemon()
        with open(daemon._pid_file, "w") as pf:
            pf.write("1")
        testbase.assert_equal(os.path.exists(daemon._pid_file), True)
        daemon._remove_pidfile()
        testbase.assert_equal(os.path.exists(daemon._pid_file), False)
    finally:
        _restore_server_paths(orig)
    return


def test_daemon_main_start_action_invokes_start():
    tmpdir, orig = _setup_temp_server_paths()
    try:
        with create_class_patch(taskerdaemon.TaskerServerDaemon, "start") as mock_start:
            mock_start.configure(return_value=None)
            with create_class_patch(argparse.ArgumentParser, "parse_args") as mock_parse:
                mock_parse.configure(return_value=argparse.Namespace(action="start", debug=False))
                taskerdaemon.tasker_daemon_main()
        testbase.assert_equal(mock_start.call_count, 1)
    finally:
        _restore_server_paths(orig)
    return


def test_daemon_main_debug_flag_forces_start():
    tmpdir, orig = _setup_temp_server_paths()
    try:
        with create_class_patch(taskerdaemon.TaskerServerDaemon, "start") as mock_start:
            mock_start.configure(return_value=None)
            with create_class_patch(taskerdaemon.TaskerServerDaemon, "stop") as mock_stop:
                mock_stop.configure(return_value=None)
                with create_class_patch(argparse.ArgumentParser, "parse_args") as mock_parse:
                    mock_parse.configure(return_value=argparse.Namespace(action="stop", debug=True))
                    taskerdaemon.tasker_daemon_main()
        testbase.assert_equal(mock_start.call_count, 1)
        testbase.assert_equal(mock_stop.call_count, 0)
    finally:
        _restore_server_paths(orig)
    return


def _create_daemon_in(tmpdir: str) -> taskerdaemon.TaskerServerDaemon:
    """
        Creates a daemon whose PID and log files live in ``tmpdir`` (nothing touches /opt or /var/run).
    """
    daemon = object.__new__(taskerdaemon.TaskerServerDaemon)
    daemon._pid_file = os.path.join(tmpdir, "tasker.pid")
    daemon._pre_daemon_logfile = os.path.join(tmpdir, "pre.log")
    daemon._daemon_logfile = os.path.join(tmpdir, "daemon.log")
    daemon._daemon_error_logfile = os.path.join(tmpdir, "error.log")
    daemon._debug_assistant = None
    return daemon


def _skip_unless_posix():
    if os.name != "posix":
        raise SkipError("The tasker daemon and its PID handling only run on POSIX hosts.")
    return


def test_daemon_umask_masks_group_and_other_write():
    """
        MYT-269: the daemon umask must mask group/other write; umask 0 made the logs, the PID file and the
        tasking directories world-writable.
    """
    testbase.assert_equal(taskerdaemon.TaskerServerDaemon.DEFAULT_UMASK & 0o022, 0o022)
    return


def test_debug_assistant_imports_and_binds_loopback():
    """
        MYT-352: 'Debugger = yes' imports DebugPyAssistant from the existing ccai.xmodules.debugging module and
        binds the unauthenticated debug endpoint to loopback.
    """
    import ccai.xmodules.debugging as debugging_module

    captured = {}

    class RecordingAssistant:
        def __init__(self, name, *, endpoint=None):
            captured["endpoint"] = endpoint
            return

    daemon = _create_daemon_in(tempfile.mkdtemp())

    with create_module_patch(debugging_module, "DebugPyAssistant") as mock_assistant:
        mock_assistant.configure(side_effect=RecordingAssistant)
        daemon.run_debug_assistant()

    testbase.assert_equal(captured["endpoint"], ("127.0.0.1", debugging_module.PORT_DEBUGPY_ASSISTANT))
    return


def test_debug_mode_runs_the_service_without_daemonizing():
    """
        MYT-353: 'start --debug' (DAEMON_DEBUG_MODE) runs the server in the foreground.
    """
    daemon = _create_daemon_in(tempfile.mkdtemp())

    calls = []
    daemon.daemonize = lambda: calls.append("daemonize")
    daemon.run = lambda: calls.append("run")

    original = taskerdaemon.DAEMON_DEBUG_MODE
    taskerdaemon.DAEMON_DEBUG_MODE = True
    try:
        daemon.start()
    finally:
        taskerdaemon.DAEMON_DEBUG_MODE = original

    testbase.assert_equal(calls, ["run"])
    return


def test_restart_waits_for_the_old_daemon_and_starts_a_new_one():
    """
        MYT-557: restart() = stop() + start().  stop() waits for the old daemon to exit (an exited, unreaped
        process does not count as running) and removes the PID file, so start() starts the service.
    """
    _skip_unless_posix()

    tmpdir = tempfile.mkdtemp()
    daemon = _create_daemon_in(tmpdir)

    old = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        with open(daemon._pid_file, "w") as pf:
            pf.write(f"{old.pid}\n")

        calls = []
        daemon.daemonize = lambda: calls.append("daemonize")
        daemon.run = lambda: calls.append("run")

        exit_code = None
        try:
            daemon.restart()
        except SystemExit as sexit:
            exit_code = sexit.code
    finally:
        old.kill()
        old.wait()

    testbase.assert_equal(exit_code, None, f"restart() exited with {exit_code} instead of starting")
    testbase.assert_equal(calls, ["daemonize", "run"])
    testbase.assert_equal(os.path.exists(daemon._pid_file), False)
    return


def test_process_exists_for_a_process_of_another_user():
    """
        MYT-557: a live process owned by another user exists (PermissionError), so start() does not delete the
        PID file of a running daemon.  PID 1 always exists.
    """
    _skip_unless_posix()

    if os.geteuid() == 0:
        raise SkipError("Running as root, every process can be signalled.")

    daemon = _create_daemon_in(tempfile.mkdtemp())

    testbase.assert_equal(daemon.process_exists(1), True)
    return
