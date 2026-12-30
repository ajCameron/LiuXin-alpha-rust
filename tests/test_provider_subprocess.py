"""Validation deadlines terminate actual workers, including Windows venv children."""

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from scripts.provider_subprocess import run_process


def running(pid):
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel.WaitForSingleObject.restype = wintypes.DWORD
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = kernel.OpenProcess(0x00100000, False, pid)
        if not handle:
            assert ctypes.get_last_error() == 87, ctypes.get_last_error()
            return False
        try:
            return kernel.WaitForSingleObject(handle, 0) == 258
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    stat = Path("/proc") / str(pid) / "stat"
    try:
        return stat.read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except FileNotFoundError:
        return False


@pytest.mark.parametrize("text", (False, True))
def test_worker_result_preserves_output_and_failure_details(text):
    command = [
        sys.executable,
        "-c",
        "import sys; print('output'); print('diagnostic', file=sys.stderr)",
    ]
    result = run_process(command, capture_output=True, text=text, timeout=20, check=True)
    assert result.args == command and result.returncode == 0
    assert result.stdout.strip() == ("output" if text else b"output")
    assert result.stderr.strip() == ("diagnostic" if text else b"diagnostic")
    command[-1] += "; sys.exit(7)"
    with pytest.raises(subprocess.CalledProcessError) as caught:
        run_process(command, capture_output=True, text=text, timeout=20, check=True)
    assert caught.value.returncode == 7
    assert caught.value.stdout == result.stdout and caught.value.stderr == result.stderr


def test_worker_can_write_to_existing_log(tmp_path):
    path = tmp_path / "worker.log"
    with path.open("w") as log:
        result = run_process(
            [sys.executable, "-c", "print('logged')"],
            stdout=log,
            stderr=subprocess.STDOUT,
            timeout=20,
        )
    assert result.returncode == 0 and result.stdout is None and result.stderr is None
    assert path.read_text().strip() == "logged"


def test_worker_timeout_terminates_real_interpreter_and_descendant(tmp_path):
    parent_path, child_path = tmp_path / "parent.pid", tmp_path / "child.pid"
    child_code = "import os,sys,time; from pathlib import Path; Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(60)"
    parent_code = """
import os,subprocess,sys,time
from pathlib import Path
subprocess.Popen([sys.executable, '-c', sys.argv[3], sys.argv[2]])
deadline = time.monotonic() + 8
while not Path(sys.argv[2]).exists():
    assert time.monotonic() < deadline, 'descendant did not start'
    time.sleep(0.01)
Path(sys.argv[1]).write_text(str(os.getpid()))
print('worker ready', flush=True)
time.sleep(60)
"""
    command = [sys.executable, "-c", parent_code, str(parent_path), str(child_path), child_code]
    pids = []
    try:
        with pytest.raises(subprocess.TimeoutExpired) as caught:
            run_process(command, capture_output=True, text=True, timeout=12)
        assert b"worker ready" in caught.value.output
        pids = [int(path.read_text()) for path in (parent_path, child_path)]
        deadline = time.monotonic() + 5
        while any(running(pid) for pid in pids) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert not any(running(pid) for pid in pids), "deadline left an actual worker running"
    finally:
        # A failing regression must still clean up only its own recorded workers.
        for path in (parent_path, child_path):
            if path.exists():
                pid = int(path.read_text())
                if running(pid):
                    if os.name == "nt":
                        subprocess.run(
                            ["taskkill", "/PID", str(pid), "/T", "/F"],
                            capture_output=True,
                            timeout=15,
                            check=False,
                        )
                    else:
                        os.kill(pid, signal.SIGKILL)
