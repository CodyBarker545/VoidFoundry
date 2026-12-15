"""Windows process tree ownership, including on cancellation and malformed output."""

import os
import queue
import subprocess
import sys
import threading
import time

import win32api
import win32job

# Never let the helper start the CLI until it belongs to our kill-on-close job.
_GATE = """
import subprocess,sys
if sys.stdin.buffer.read(1) != b'!':
    sys.exit(126)
sys.exit(subprocess.run(sys.argv[1:], input=sys.stdin.buffer.read()).returncode)
"""


def lines(argv, cwd, prompt, timeout, cancel, *, probe=False):
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {
            "SYSTEMROOT",
            "WINDIR",
            "TEMP",
            "TMP",
            "USERPROFILE",
            "APPDATA",
            "LOCALAPPDATA",
            "HOMEDRIVE",
            "HOMEPATH",
            "PROGRAMFILES",
            "PATH",
            "PATHEXT",
            "COMSPEC",
        }
    }
    deadline = time.monotonic() + timeout
    job = win32job.CreateJobObject(None, "")
    kind = win32job.JobObjectExtendedLimitInformation
    limits = win32job.QueryInformationJobObject(job, kind)
    limits["BasicLimitInformation"]["LimitFlags"] |= (
        win32job.JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    )
    win32job.SetInformationJobObject(job, kind, limits)
    messages = queue.Queue()
    with subprocess.Popen(
        [sys.executable, "-I", "-S", "-c", _GATE, *argv],
        cwd=cwd,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if probe else subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    ) as proc:

        def read():
            try:
                total = 0
                while data := proc.stdout.readline(262145):
                    total += len(data)
                    if len(data) > 262144 or total > 2097152:
                        messages.put(False)
                        return
                    messages.put(data)
            finally:
                messages.put(None)

        reader = threading.Thread(target=read, daemon=True)
        try:
            handle = win32api.OpenProcess(0x0101, False, proc.pid)
            try:
                win32job.AssignProcessToJobObject(job, handle)
            finally:
                handle.Close()
            reader.start()
            proc.stdin.write(b"!" + prompt.encode())
            proc.stdin.close()
            eof = False
            while not eof or proc.poll() is None:
                if cancel.is_set():
                    raise InterruptedError
                if time.monotonic() >= deadline:
                    raise TimeoutError
                try:
                    value = messages.get(timeout=0.04)
                except queue.Empty:
                    continue
                if value is False:
                    raise ValueError("output limit")
                if value is None:
                    eof = True
                else:
                    yield value.decode("utf8", errors="replace").strip()
            if proc.returncode and not (probe and proc.returncode == 1):
                raise subprocess.CalledProcessError(proc.returncode, "provider")
        finally:
            job.Close()
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=3)
            if reader.is_alive():
                reader.join(timeout=2)
