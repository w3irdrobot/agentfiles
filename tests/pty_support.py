"""Drive a command on a pseudo-terminal for the keel CLI tests."""

import os
import pty
import select
import subprocess
import time

PTY_TIMEOUT_SECONDS = 60


def run_pty(argv, *, env, cwd, input_bytes=b"", timeout=PTY_TIMEOUT_SECONDS):
    """Run argv with stdin on a pseudo-terminal and feed it input_bytes.

    Returns the exit code and everything the terminal displayed.
    """
    master, slave = pty.openpty()
    process = subprocess.Popen(
        [str(arg) for arg in argv],
        cwd=cwd,
        env=env,
        stdin=slave,
        stdout=slave,
        stderr=slave,
        close_fds=True,
    )
    os.close(slave)
    if input_bytes:
        try:
            os.write(master, input_bytes)
        except OSError:
            pass

    output = b""
    deadline = time.monotonic() + timeout
    timed_out = False
    while True:
        if time.monotonic() > deadline:
            timed_out = True
            break
        ready, _, _ = select.select([master], [], [], 1.0)
        if not ready:
            continue
        try:
            chunk = os.read(master, 4096)
        except OSError:
            break
        if not chunk:
            break
        output += chunk
    os.close(master)

    if timed_out:
        process.kill()
    returncode = process.wait()
    if timed_out:
        raise AssertionError("pty command timed out waiting for the child to exit")
    return returncode, output.decode(errors="replace")
