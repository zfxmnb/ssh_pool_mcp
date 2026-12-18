"""Monitor one OpenSSH master connection through the parent pipe."""

import os
import select
import signal
import subprocess
import sys
from pathlib import Path
from types import FrameType


def main() -> None:
    """Monitor the broker pipe and stop the SSH master on parent disconnect."""
    stopping = False

    def shutdown(signum: int, frame: FrameType | None) -> None:
        """Terminate the monitored SSH process during shutdown.

        Args:
            signum: Received signal number.
            frame: Interrupted stack frame (unused).
        """
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    # Socket path is removed on cleanup; remaining args are passed to OpenSSH.
    socket = Path(sys.argv[1])
    with subprocess.Popen(
        ["/usr/bin/ssh", *sys.argv[2:]],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
    ) as child:
        try:
            # Report the real SSH PID so the pool can expose it as master_pid.
            print(child.pid, flush=True)
            while not stopping and child.poll() is None:
                # The pipe reports EOF even if the broker is forcibly terminated.
                if select.select([0], [], [], 0.2)[0] and not os.read(0, 1):
                    break
        finally:
            # Terminate the SSH child gracefully, escalating to SIGKILL if needed.
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait(timeout=1)
            # Remove the control socket if OpenSSH left it behind.
            if socket.is_socket():
                socket.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
