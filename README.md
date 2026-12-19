# SSH Pool MCP

[Chinese version](README.zh-CN.md)

Run remote commands over SSH from an AI agent, with connections reused across project sessions. Supports Codex, Claude Code, Cursor, Gemini CLI, Copilot CLI, OpenCode and Antigravity.

## Use cases

- Run your agent locally while working on a memory-constrained server over SSH.
- Keep the agent and its local credentials on your machine while operating through an SSH account with appropriate permissions.
- Run Claude Code in a container or VM and work on a host over SSH. Container installation or a bridge to an MCP server on the host requires separate integration of transport, networking and SSH credentials.

```text
Local agent → ssh_pool MCP → local connection pool → SSH → target host
```

The MCP client starts the server automatically. Installation does not require a target or initiate a connection. Targets can be authorized temporarily or saved for a project or shared across projects.

## Requirements

- macOS or Ubuntu on WSL 2, Bash, Python 3.11+ with venv and pip, and `/usr/bin/ssh`. Installing dependencies requires network access.
- The server uses Unix locks, Unix sockets and OpenSSH connection multiplexing; Windows clients run it through WSL.
- After confirmation, the installer creates or checks the virtual environment and installs runtime dependencies from `requirements.txt`. A `--dry-run` only previews changes.
- Permission to start subprocesses and create Unix sockets, plus network access to a target running SSH and POSIX `sh`.
- SSH keys or ssh-agent. Verify the host fingerprint through a trusted channel.

### Windows and WSL

Windows clients can launch the MCP server in Ubuntu on WSL 2. Install Python 3.11+, `python3-venv`, pip and the OpenSSH client in Ubuntu, for example with `sudo apt update && sudo apt install python3 python3-venv openssh-client`. Network access is needed for dependencies. Native Windows server execution remains unsupported.

For a new setup, run `wsl --install -d Ubuntu` in Windows PowerShell and restart Windows if prompted. Run `wsl -d Ubuntu` to complete the distribution's first-user setup, then use `wsl --list --verbose` to confirm Ubuntu is installed and using WSL 2. Run the `apt` command above in Ubuntu and check `python3 --version`. Windows also needs Python 3.11+ on PATH for the installer; check `python --version` in PowerShell. Installing WSL may require Windows administrator privileges and virtualization support.

Windows and Linux virtual environments cannot be shared. The Windows installer uses a separate environment in the WSL user's home and can use the Windows source checkout. For clients running inside WSL, use a separate Linux checkout and follow the Bash source installation steps below.

SSH uses the MCP process's Linux user `~/.ssh/config`, `known_hosts`, keys and `SSH_AUTH_SOCK`. Windows keys and its SSH agent are not automatically available in WSL. Configure a key and agent securely inside WSL or arrange a trusted agent bridge, and verify host fingerprints through a trusted channel. The default temporary authorization method requires a client supporting MCP forms; the macOS dialog is unavailable on WSL.

For Antigravity, the Windows installer adds `--approval windows` to use a Windows desktop confirmation dialog for temporary access and saving targets. Only an explicit Yes grants authorization. Other clients use MCP forms by default. This requires an interactive Windows desktop and Windows PowerShell accessible from WSL; failure to show the dialog does not grant authorization. For an existing Antigravity registration, append `--approval` and `windows` to the server arguments and reload the client.

To reuse an existing key pair, securely copy its private key into the Linux user's `~/.ssh/`, set the directory to mode `700` and the private key to mode `600`, and configure `IdentityFile` in the WSL SSH config. Do not overwrite an existing key. Load passphrase-protected keys into the WSL ssh-agent because MCP uses non-interactive SSH. A suitable agent bridge can avoid copying the private key. Windows and WSL maintain separate `known_hosts` files.

## Quick start

### Windows client (WSL)

From the source directory in Windows PowerShell with Python 3.11+:

```powershell
python .\install_windows.py --project "D:\Code\your-project" --agents codex --dry-run
python .\install_windows.py --project "D:\Code\your-project" --agents codex --yes
```

The default distribution is `Ubuntu`; use `--distro` for another installed distribution. The installer creates a WSL virtual environment and registers the Windows client for the project. Reload the client and call `list_targets` to verify. Source and project paths must be accessible to that distribution via `wslpath`; keep the source directory in place. The Windows installer supports project-local registration only.

Replace `--project` with the existing project directory where the client will use MCP, and select the client with `--agents`: `codex`, `claude`, `cursor`, `gemini`, `copilot`, `opencode`, `antigravity`, or `all`. Preview requires a working WSL distribution but does not install dependencies or write registrations. Use `--wsl-user administrator` to install and run as a specific WSL user. Without it, the distribution's default Linux user is used; if that user changes, check the virtual environment and SSH configuration again.

### macOS / client inside WSL

From the source directory, run the interactive installer:

```bash
bash install.sh --source
```

Or choose a scope and clients explicitly:

```bash
# Register for the current user
bash install.sh --source --scope global --agents codex,claude --yes

# Register for one project
bash install.sh --source --scope local --project "/path/to/project" --agents codex,claude --yes

# Preview without writing
bash install.sh --source --scope local --project "/path/to/project" --agents codex --dry-run
```

Source installation creates `.venv` and registers absolute paths, so keep the source directory. `--agents` accepts `codex`, `claude`, `cursor`, `gemini`, `copilot`, `opencode`, `antigravity`, or `all`. The installer uses supported native client commands when available and otherwise merges client configuration.

Reload the client or start a new session and ask:

```text
Use ssh_pool to connect temporarily to 192.0.2.10 as deploy and check disk usage.
Use this target only for this session and do not save it.
```

The agent can call `list_targets`, then `prepare_ssh` when there is no project inventory. After approval, the first command opens the connection. Temporary authorization lasts up to 30 minutes. If the agent does not select the tool automatically, ask it to use `ssh_pool` explicitly.

For agent-assisted installation on macOS or with a client inside WSL, see the [installation prompts](AGENT_INSTALL.md) and [installation reference](docs/reference.md). The prompts do not currently cover the Windows client WSL bridge.

## Installation options

The Bash commands in this section are for macOS or clients running inside WSL. Windows clients should use the PowerShell installer above.

### Standalone installation

This copies the program to a separate directory, so the source can be removed afterward:

```bash
# Interactive installer from the source or extracted package
bash install.sh

# Project scope
bash install.sh --scope local --project "/path/to/project" --agents codex --yes

# User scope
bash install.sh --scope global --agents codex,claude --yes
```

The local runtime is stored in `.ssh-pool/runtime/` within the project, and the global runtime in `~/.local/share/ssh-pool-mcp/`. Each installation directory has its own pool. A global server looks for project configuration in the client's startup directory.

The online installer is also available. Verify its source first. Download the source instead if you need to inspect it or pin a version.

```bash
curl -fsSL https://raw.githubusercontent.com/zfxmnb/ssh_pool_mcp/HEAD/install.sh | bash
```

### Register with a client command

Run these commands from the source directory and choose the client you use:

```bash
SRC="$(pwd -P)"
python3 -m venv "$SRC/.venv"
"$SRC/.venv/bin/python" -m pip install -r "$SRC/requirements.txt"

codex mcp add ssh_pool -- "$SRC/.venv/bin/python" "$SRC/server.py"
claude mcp add --scope user --transport stdio ssh_pool -- "$SRC/.venv/bin/python" "$SRC/server.py"
```

For a manual Codex registration, set `tool_timeout_sec = 480` and `env_vars = ["SSH_AUTH_SOCK"]` under `[mcp_servers.ssh_pool]`. The source installer adds missing settings to new Codex user registrations and preserves existing settings. More clients and project registrations are covered in the [reference](docs/reference.md).

## Configure SSH targets

SSH targets have three distinct forms. The scope used to install MCP is independent of the target's scope:

| Type | Meaning and purpose | How to use |
| --- | --- | --- |
| Project | Persisted in the current project's `.ssh-pool/targets.toml` for later sessions in that project. | Default `scope="project"`; use `save_target` only when explicitly asked to persist it. |
| Shared | Persisted in the MCP user's `~/.ssh-pool/shared.toml` for use across that user's projects. In WSL this is the Linux user's home. | Use `scope="global"` explicitly to save, list, and execute against a shared target. |
| Temporary | An authorization for a specific target without writing it to an inventory, intended for the current session. | When the project has no inventory and is not in strict project mode, authorize the target and use the returned temporary `session_id`. It lasts up to 30 minutes and can be revoked earlier on close or disconnect. |

Project and shared inventories never fall back to one another; ask the user when the target or scope is ambiguous. Strict `--project` mode permits only project targets and does not offer shared scope or temporary authorization. Saving or authorizing a target does not immediately connect over SSH.

### Save a target in chat

```text
Save 192.0.2.10 to the current project with user deploy, port 2222,
and remote directory /srv/app. Do not connect yet.
```

The agent requests confirmation through `save_target` before writing `.ssh-pool/targets.toml`. Defaults are `root`, port `22` and `~/`. You can also ask it to save the current temporary target.

Explicitly request a shared target to save it in `~/.ssh-pool/shared.toml`. Use `scope="global"` when listing or executing against it. Calls use the project inventory by default and do not automatically fall back to the shared inventory. Installation scope and target scope are independent.

### Configure from the command line

These commands are for source or standalone installations on macOS or inside WSL. For Windows clients using the WSL installer, prefer `save_target` in chat; do not run these Linux commands with the Windows `.venv`.

```bash
# Source installation, interactive
.venv/bin/python cli.py config --project "/path/to/project"

# Source installation, non-interactive
.venv/bin/python cli.py config --project "/path/to/project" \
  --ip 192.0.2.10 --user deploy --port 2222 --cwd '/srv/app'

# Standalone project installation, from the project root
./.ssh-pool/ssh-pool config --ip 192.0.2.10

# Standalone user installation
ssh-pool config --project "/path/to/project" --ip 192.0.2.10
```

Without `--ip`, the command prompts for values. With `--ip`, it writes directly. The legacy `.codex/ssh-targets.toml` is migrated to the new location unless the two inventories conflict.

You may also edit the inventory:

```toml
[[targets]]
ip = "192.0.2.10"
user = "deploy"
port = 2222
cwd = "/srv/app"
```

IPv4 and IPv6 literals are supported. `cwd` is optional and must be an absolute path or begin with `~/`. If an IP has multiple accounts or ports, select a unique target.

### Initialize strict project mode

For macOS or clients inside WSL, the initialization wizard creates a project inventory, client registrations and agent instructions. Do not use it to overwrite a Windows client's WSL bridge registration:

```bash
.venv/bin/python init_project.py

.venv/bin/python init_project.py "/path/to/project" \
  --ip 192.0.2.10 --user deploy --port 2222 --cwd '/srv/app' --agents codex,claude
```

The default project directory is `./targets/<ip>` and is created when needed. Initialization uses `--project`, which only permits the project inventory. A normal local installation uses `--workspace` and can offer temporary setup when there is no inventory.

## First connection

Verify the host fingerprint through a trusted channel, then test SSH from the source directory in the environment running MCP. For a Windows client using WSL, use the same distribution and Linux user:

```bash
/usr/bin/ssh -F ./ssh_config -p 2222 deploy@192.0.2.10 'id -un'
/usr/bin/ssh -F ./ssh_config -o BatchMode=yes -o StrictHostKeyChecking=yes \
  -p 2222 deploy@192.0.2.10 'pwd'
```

The project `ssh_config` includes `~/.ssh/config`. Configure a key or use ssh-agent.

```text
Use ssh_pool to list project SSH targets without connecting.
Run pwd twice on project target 192.0.2.10 and report whether the connection was reused.
Check disk space on shared target 192.0.2.11 using global scope.
```

| MCP tool | Purpose |
| --- | --- |
| `list_targets` | List targets and obtain a session ID |
| `prepare_ssh` | Request temporary authorization when the project has no inventory |
| `request_local_approval` | Start a desktop confirmation after the user explicitly asks to confirm again |
| `check_local_approval` | Check desktop confirmation status and consume an approved temporary session |
| `save_target` | Save a project or shared target after confirmation |
| `open_session` | Create an independent session |
| `ssh_exec` | Run a command on a target |
| `session_status`, `close_session` | Inspect or release session connections |

Commands run in separate remote shells. Put steps that need shared variables in one command. Local file tools continue to operate locally. Check `status`, `exit_code` and truncation flags. After a timeout or disconnect, verify remote state before retrying.

If an MCP confirmation form is canceled or unavailable, the agent must stop. Only after the user explicitly requests a new confirmation may it call `request_local_approval` to display a Windows/WSL or macOS desktop dialog, then check the result using `check_local_approval`. The dialog itself does not connect to SSH; temporary authorization is created only after explicit approval and a successful check within two minutes. Denial, cancellation, timeout, or an unavailable dialog never grants access and must not trigger an automatic retry. Requests are bound to the originating MCP connection, client, and client-provided thread ID; if no thread ID is supplied, separate chats on the same MCP connection cannot be additionally distinguished. The dialog requires an interactive desktop; no headless terminal confirmation is provided.

For exceptional cases, add `--allow-direct-authorization` to the MCP server's startup arguments and restart the client to expose `authorize_ssh_direct`. It creates a temporary session for the specified target without displaying a confirmation dialog; it does not save the target or immediately connect, and existing session scope and expiry rules apply. **When enabled, the client can invoke this tool directly and the server cannot verify that the request came from the user.** It is disabled by default and unavailable in strict `--project` mode. Enable it only for trusted clients and environments, and remove the argument and restart when it is no longer needed. A cancellation or denial does not automatically invoke it.

## Connection pool and security

Defaults allow four SSH master connections per IP, 32 globally, and a 600-second idle timeout. Adjust `pool.toml` and restart the pool or wait for the old process to exit.

Remote permissions are determined by the SSH account. `cwd` does not restrict accessible paths. Use trusted projects, review targets and commands, and avoid committing sensitive configuration. Changes to the project root, `.ssh-pool` or `.codex` directory can invalidate a temporary authorization.

## Tests

Run in the macOS or WSL source installation environment:

```bash
.venv/bin/python -m unittest discover -s tests -v

# Optional local SSH loopback test
.venv/bin/python -m pip install asyncssh==2.24.2
.venv/bin/python tests/loopback.py
```

Loopback tests use temporary keys and local OpenSSH. Test your actual target's network and authentication separately.

## Set up SSH public key authentication

Run these commands as the macOS or WSL user running MCP. Replace `192.0.2.10`, `deploy` and `2222` with the target IP, user and port. Installing the public key requires an existing way to log in to the target account.

**1. Generate a key**

```bash
ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519
```

If the key already exists, reuse its public key rather than overwriting it. Keep the private key on your machine; do not commit or share it. A passphrase is recommended; load a passphrase-protected key into an `ssh-agent` available to MCP for non-interactive login.

**2. Install the public key**

Obtain the server's host fingerprint through a trusted channel and verify it when prompted. Install the public key using an existing login method; this may require the target account password:

```bash
ssh-copy-id -i ~/.ssh/id_ed25519.pub -p 2222 deploy@192.0.2.10
```

If you cannot log in, ask the administrator to add the `.pub` file contents to the target account's `~/.ssh/authorized_keys`.

If `ssh-copy-id` is unavailable, install `openssh-client` on Ubuntu, or install `openssh` with Homebrew on macOS and ensure its commands are on PATH.

**3. Verify**

From the source directory, verify that authentication succeeds without prompts:

```bash
/usr/bin/ssh -F ./ssh_config -o BatchMode=yes -o StrictHostKeyChecking=yes \
  -p 2222 deploy@192.0.2.10 'id -un'
```

For a passphrase-protected key, start or connect to `ssh-agent` in the MCP environment and run `ssh-add ~/.ssh/id_ed25519`; the MCP client and pool must be able to access that agent. If you use a custom key filename, configure its `IdentityFile` for the target in `~/.ssh/config`. The target still needs MCP configuration or temporary authorization.
