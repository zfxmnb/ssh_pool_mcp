# SSH Pool MCP

[Chinese version](README.zh-CN.md)

Run remote commands over SSH from an AI agent, with connections reused across project sessions. Supports Codex, Claude Code, Cursor, Gemini CLI, Copilot CLI, OpenCode and Antigravity.

## Use cases

- Run your agent locally while working on a memory-constrained server over SSH.
- Keep the agent and its local credentials on your machine while operating through an SSH account with appropriate permissions.
- Run Claude Code in a container or VM and work on a host over SSH. The MCP server currently targets macOS. Linux containers and a bridge to a macOS MCP server are not provided and require separate integration.

```text
Local agent → ssh_pool MCP → local connection pool → SSH → target host
```

The MCP client starts the server automatically. Installation does not require a target or initiate a connection. Targets can be authorized temporarily or saved for a project or shared across projects.

## Requirements

- macOS, Bash, Python 3.11+ with venv and pip, and `/usr/bin/ssh`. Installing dependencies requires network access.
- Permission to start subprocesses and create Unix sockets, plus network access to a target running SSH and POSIX `sh`.
- SSH keys or ssh-agent. Verify the host fingerprint through a trusted channel.

## Quick start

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

For agent-assisted installation, see the [installation prompts](AGENT_INSTALL.md) and the [installation reference](docs/reference.md).

## Installation options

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

### Save a target in chat

```text
Save 192.0.2.10 to the current project with user deploy, port 2222,
and remote directory /srv/app. Do not connect yet.
```

The agent requests confirmation through `save_target` before writing `.ssh-pool/targets.toml`. Defaults are `root`, port `22` and `~/`. You can also ask it to save the current temporary target.

Explicitly request a shared target to save it in `~/.ssh-pool/shared.toml`. Use `scope="global"` when listing or executing against it. Calls use the project inventory by default and do not automatically fall back to the shared inventory. Installation scope and target scope are independent.

### Configure from the command line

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

The initialization wizard creates a project inventory, client registrations and agent instructions:

```bash
.venv/bin/python init_project.py

.venv/bin/python init_project.py "/path/to/project" \
  --ip 192.0.2.10 --user deploy --port 2222 --cwd '/srv/app' --agents codex,claude
```

The default project directory is `./targets/<ip>` and is created when needed. Initialization uses `--project`, which only permits the project inventory. A normal local installation uses `--workspace` and can offer temporary setup when there is no inventory.

## First connection

Verify the host fingerprint through a trusted channel, then test SSH from the source directory:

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
| `save_target` | Save a project or shared target after confirmation |
| `open_session` | Create an independent session |
| `ssh_exec` | Run a command on a target |
| `session_status`, `close_session` | Inspect or release session connections |

Commands run in separate remote shells. Put steps that need shared variables in one command. Local file tools continue to operate locally. Check `status`, `exit_code` and truncation flags. After a timeout or disconnect, verify remote state before retrying.

## Connection pool and security

Defaults allow four SSH master connections per IP, 32 globally, and a 600-second idle timeout. Adjust `pool.toml` and restart the pool or wait for the old process to exit.

Remote permissions are determined by the SSH account. `cwd` does not restrict accessible paths. Use trusted projects, review targets and commands, and avoid committing sensitive configuration. Changes to the project root, `.ssh-pool` or `.codex` directory can invalidate a temporary authorization.

## Tests

```bash
python3 -m unittest discover -s tests -v

# Optional local SSH loopback test
python3 -m pip install asyncssh==2.24.2
python3 tests/loopback.py
```

Loopback tests use temporary keys and local OpenSSH. Test your actual target's network and authentication separately.

## Set up SSH public key authentication

Replace `192.0.2.10`, `deploy` and `2222` with the target IP, user and port.

**1. Generate a key and load it into ssh-agent**

```bash
mkdir -p ~/.ssh && chmod 700 ~/.ssh
ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519_ssh_pool
ssh-add ~/.ssh/id_ed25519_ssh_pool
```

Use a passphrase. If the key already exists, choose another name to avoid overwriting it. Keep the private key on your machine and do not commit or share it.

**2. Install the public key**

Obtain the server's host fingerprint through a trusted channel and verify it on the first connection. Append the public key using an existing login method. This may require the server account password.

```bash
ssh -o StrictHostKeyChecking=ask -p 2222 deploy@192.0.2.10 'id -un'
cat ~/.ssh/id_ed25519_ssh_pool.pub | ssh -o StrictHostKeyChecking=yes -p 2222 deploy@192.0.2.10 \
  'umask 077; mkdir -p ~/.ssh && chmod 700 ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys'
```

If you cannot log in, ask the administrator to add the `.pub` file contents to the target account's `~/.ssh/authorized_keys`.

**3. Configure and verify**

Add this entry to `~/.ssh/config`, using the target IP configured in MCP:

```sshconfig
Host 192.0.2.10
    IdentityFile ~/.ssh/id_ed25519_ssh_pool
```

From the source directory, verify that authentication succeeds without prompts:

```bash
/usr/bin/ssh -F ./ssh_config -o BatchMode=yes -o StrictHostKeyChecking=yes \
  -p 2222 deploy@192.0.2.10 'id -un'
```

If `ssh-add` cannot connect to an agent, start or enable `ssh-agent`. Ensure the MCP client and connection pool can access the agent containing the key. The target still needs MCP configuration or temporary authorization.
