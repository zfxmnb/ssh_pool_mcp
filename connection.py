"""Manage one OpenSSH master connection and its remote command subprocesses."""

import asyncio
import secrets
import shlex
import sys
from asyncio.subprocess import DEVNULL, PIPE, Process
from time import monotonic

from common import ROOT, RUNTIME, Request

# System OpenSSH binary used for both the master and per-command clients.
SSH = "/usr/bin/ssh"
# Maximum retained stdout/stderr bytes per stream (64 KiB).
OUTPUT_LIMIT = 65536


async def stop(process: Process) -> None:
    """Stop a subprocess and wait for its exit.

    Args:
        process: Subprocess to terminate gracefully, then kill if needed.
    """
    if process.returncode is not None:
        return
    try:
        process.terminate()
        try:
            await asyncio.wait_for(process.wait(), 2)
        except TimeoutError:
            # Escalate to SIGKILL when graceful termination exceeds two seconds.
            if process.returncode is None:
                process.kill()
                await asyncio.wait_for(process.wait(), 1)
    except ProcessLookupError:
        # The process exited between the check and termination.
        return


async def read_output(stream: asyncio.StreamReader) -> tuple[str, bool]:
    """Drain a stream while retaining bounded output and reporting truncation.

    Args:
        stream: Process stdout or stderr stream.

    Returns:
        Tuple of decoded retained output (UTF-8 with replacement) and a boolean
        indicating whether any bytes beyond the limit were discarded.
    """
    data = bytearray()
    truncated = False
    # Keep reading after the limit so the child never blocks on a full pipe.
    while block := await stream.read(16384):
        remaining = OUTPUT_LIMIT - len(data)
        data.extend(block[:remaining])
        truncated |= len(block) > remaining
    return data.decode(errors="replace"), truncated


class Connection:
    """Manage one SSH master connection and its remote command subprocesses."""

    def __init__(self, req: Request):
        """Set up connection options and reuse identity from the validated request.

        Args:
            req: Request whose key and target configure the master connection.
        """
        # Reuse key: scope plus target identity (ip, user, port).
        self.key = req.key
        # True while a command holds this connection; idle when False.
        self.busy = False
        # Monotonic timestamp of the last successful use, used for idle eviction.
        self.last_used = monotonic()
        # Private ControlPath socket unique to this master connection.
        self.socket = RUNTIME / secrets.token_hex(10)
        # Supervisor subprocess wrapping the actual SSH master process.
        self.master: Process | None = None
        # PID of the real SSH process reported by ssh_guard.
        self.ssh_pid: int | None = None
        # Background reader retaining bounded stderr for failure messages.
        self.errors: asyncio.Task[tuple[str, bool]] | None = None
        target = req.target
        # Base SSH options shared by the master and per-command clients.
        self.options = [
            SSH,
            "-F",
            str(ROOT / "ssh_config"),
            "-T",
            "-S",
            str(self.socket),
            "-l",
            target.user,
            "-p",
            str(target.port),
            # Non-interactive mode with strict host key checks.
            "-o",
            "BatchMode=yes",
            "-o",
            "StrictHostKeyChecking=yes",
            # Disable all forwarding and local command execution for safety.
            "-o",
            "ClearAllForwardings=yes",
            "-o",
            "ForwardAgent=no",
            "-o",
            "ForwardX11=no",
            "-o",
            "PermitLocalCommand=no",
            "-o",
            "ControlPersist=no",
            "-o",
            "ForkAfterAuthentication=no",
            "-o",
            "RemoteCommand=none",
            "-o",
            f"HostName={target.ip}",
        ]
        # Host IP used in log messages.
        self.host = target.ip

    def alive(self) -> bool:
        """Return whether the SSH master remains available.

        Returns:
            True when the supervisor is running and its control socket exists.
        """
        return (
            self.master is not None
            and self.master.returncode is None
            and self.socket.is_socket()
        )

    async def connect(self) -> None:
        """Start the monitored SSH master and wait until it is ready.

        Raises:
            TimeoutError: If startup exceeds 15 seconds.
            ConnectionError: If the supervisor fails or SSH exits before ready.
        """
        async with asyncio.timeout(15):
            # Launch ssh_guard.py which supervises OpenSSH and reports its PID on stdout.
            self.master = await asyncio.create_subprocess_exec(
                sys.executable,
                "-S",
                str(ROOT / "ssh_guard.py"),
                str(self.socket),
                *self.options[1:],
                "-M",
                "-N",
                "-o",
                "ConnectTimeout=10",
                "-o",
                "ServerAliveInterval=15",
                "-o",
                "ServerAliveCountMax=2",
                self.host,
                stdin=PIPE,
                stdout=PIPE,
                stderr=PIPE,
            )
            assert self.master.stderr and self.master.stdout
            self.errors = asyncio.create_task(read_output(self.master.stderr))
            pid = await self.master.stdout.readline()
            # The supervisor prints the numeric SSH PID immediately after spawning it.
            if not pid.strip().isdigit():
                details, _ = await asyncio.shield(self.errors)
                raise ConnectionError(f"SSH monitor failed to start: {details.strip()}")
            self.ssh_pid = int(pid)
            # Wait for the control socket to appear or for the process to fail.
            while not self.alive():
                if self.master.returncode is not None:
                    details, _ = await asyncio.shield(self.errors)
                    raise ConnectionError(f"SSH connection failed: {details.strip()}")
                await asyncio.sleep(0.03)

    async def close(self) -> None:
        """Stop the master and clean up its monitoring resources."""
        try:
            # Closing stdin signals ssh_guard to terminate the SSH child.
            if self.master and self.master.stdin:
                self.master.stdin.close()
            if self.master:
                await stop(self.master)
        finally:
            # Cancel the stderr reader and remove the control socket.
            if self.errors:
                self.errors.cancel()
                await asyncio.gather(self.errors, return_exceptions=True)
            self.socket.unlink(missing_ok=True)

    async def execute(self, req: Request) -> dict[str, object]:
        """Execute req over the master and return status, output and exit details.

        Args:
            req: Validated request containing command, directory and timeout.

        Returns:
            Dictionary with status, exit_code, stdout/stderr text and truncation flags.
        """
        directory = req.cwd or req.target.cwd
        command = req.command
        if directory:
            # Expand the home directory remotely and quote the remaining path.
            path = (
                '"${HOME:?}"/' + shlex.quote(directory[2:])
                if directory.startswith("~/")
                else shlex.quote(directory)
            )
            # Fail with a distinct exit code (125) if changing directory fails.
            command = f"cd {path} || exit 125\n{command}"
        # Prevent a direct connection when the master is unavailable.
        async with asyncio.timeout(req.timeout_s):
            # Spawn a short-lived client that must multiplex through the master socket.
            proc = await asyncio.create_subprocess_exec(
                *self.options,
                "-o",
                "ControlMaster=no",
                "-o",
                "ProxyCommand=/usr/bin/false",
                self.host,
                "sh -c " + shlex.quote(command),
                stdin=DEVNULL,
                stdout=PIPE,
                stderr=PIPE,
            )
            assert proc.stdout and proc.stderr
            stdout = asyncio.create_task(read_output(proc.stdout))
            stderr = asyncio.create_task(read_output(proc.stderr))
            try:
                # Wait for exit and both stream drains together so truncation is complete.
                code, out, err = await asyncio.gather(proc.wait(), stdout, stderr)
            finally:
                # Cancel pending readers and ensure the child is stopped on timeout/cancel.
                stdout.cancel()
                stderr.cancel()
                await asyncio.gather(stdout, stderr, return_exceptions=True)
                await stop(proc)
        return {
            # Signal-terminated local SSH or exit 255 means remote state is unknown.
            "status": "unknown" if code < 0 or code == 255 else "completed",
            "exit_code": code,
            "stdout": out[0],
            "stderr": err[0],
            "stdout_truncated": out[1],
            "stderr_truncated": err[1],
        }
