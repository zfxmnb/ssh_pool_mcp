# Installation and configuration reference

Runs on the local macOS machine and targets remote hosts with POSIX sh. One installation directory corresponds to one local connection pool. Multiple projects, clients and chat sessions for the same user should point to the same installation. The pool communicates over a private Unix socket and does not listen on a TCP port.

Choose [use the local source directly](#install-from-existing-source) or [copy to a standalone directory](#quick-install) according to your workflow. If an `ssh_pool` registration already exists, verify its path first to avoid duplicate installations.

## Install from existing source

Suited to users who keep the same source directory on this machine long term. Requires Python 3.11+ (with venv and pip), Bash and `/usr/bin/ssh`. Work from a trusted repository root or extracted directory and keep the whole directory and `.venv`; do not use source mode from a temporary directory or `curl | bash`. Choose either script registration or manual registration below.

### Prepare the environment and register with a script

```bash
# Interactively choose scope, project and clients
bash install.sh --source

# User-level installation using Codex as an example. Preview first, then execute
bash install.sh --source --scope global --agents codex --dry-run
bash install.sh --source --scope global --agents codex --yes

# Wire up multiple clients in one project only. Replace the project path
bash install.sh --source --scope local --project "/path/to/project" --agents claude,codex --yes
```

`--source` creates or reuses `.venv` in the source directory, installs the dependencies in `requirements.txt`, and registers `.venv/bin/python` and `server.py` by absolute path. It does not copy the server program, create an `ssh-pool` launcher command, initialize targets or connect to hosts. All registrations pointing to the same source directory share the pool. Project-scoped registration passes `--workspace` to bind the project; user-scoped registration looks for the project inventory based on the client's startup directory.

| Client | User level | Project level |
| --- | --- | --- |
| [Codex](https://developers.openai.com/codex/mcp/) | `codex mcp add` | Merge project TOML |
| [Claude Code](https://code.claude.com/docs/en/mcp) | `claude mcp add --scope user` | `claude mcp add --scope project` |
| [Gemini CLI](https://geminicli.com/docs/tools/mcp-server/) | `gemini mcp add --scope user` | `gemini mcp add --scope project` |
| [Copilot CLI](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-mcp-servers) | `copilot mcp add` | Shares `.mcp.json` with Claude Code |
| [Antigravity](https://antigravity.google/docs/mcp/) | `agy mcp add` | Merge project JSON |
| Cursor, OpenCode | Merge user configuration | Merge project configuration |

The preview lists the native commands that will run or the files that will be written. When a matching CLI is not found, configuration files are merged instead. If a native command is declined, times out or fails verification, installation stops and does not rewrite configuration to bypass the error. Earlier successful registrations are preserved. Re-running skips matching registrations and stops on a same-name conflict. Backups of existing configuration are saved under the project's `.ssh-pool/backups/` or the user's `~/.local/share/ssh-pool-mcp-backups/`; do not commit or share them.

### Register manually with Agent-native commands

Run the setup steps below from the source root, then choose the registration command you need in the same terminal. Before registering manually, check whether the client already has an `ssh_pool` server to avoid overwriting another installation.

```bash
SRC="$(pwd -P)"
PY="$SRC/.venv/bin/python"
SERVER="$SRC/server.py"
python3 -m venv "$SRC/.venv"
"$PY" -m pip install -r "$SRC/requirements.txt"
"$PY" "$SERVER" --help
```

For user-scoped registration, run one line for your client.

```bash
codex mcp add ssh_pool -- "$PY" "$SERVER"
claude mcp add --scope user --transport stdio ssh_pool -- "$PY" "$SERVER"
gemini mcp add --scope user ssh_pool "$PY" "$SERVER"
copilot mcp add ssh_pool -- "$PY" "$SERVER"
agy mcp add ssh_pool -- "$PY" "$SERVER"
```

For project-scoped registration, replace `PROJECT` with the trusted target project root. The commands below use the absolute source paths saved in the previous step. Choose one line for Claude Code or Gemini CLI as needed.

```bash
PROJECT="/path/to/project"
(cd "$PROJECT" && claude mcp add --scope project --transport stdio ssh_pool -- "$PY" "$SERVER" --workspace "$PWD")
(cd "$PROJECT" && gemini mcp add --scope project ssh_pool "$PY" "$SERVER" --workspace "$PWD")
```

After registering, reload the client and ask the Agent to "call only ssh_pool's list_targets and do not connect to hosts". Without a project inventory it should return `needs_input`; with an inventory it should list the corresponding targets. When using ssh-agent, make sure the client passes `SSH_AUTH_SOCK` to MCP. Configuration written by native CLIs may omit the timeout and environment variables set by script merging; for Codex, for example, add `env_vars = ["SSH_AUTH_SOCK"]` and `tool_timeout_sec = 480` under `[mcp_servers.ssh_pool]`.

New Codex user-scoped registrations created by the source installer fill in these defaults; existing registrations keep user settings and warn when fields are missing. During temporary authorization, changes to the contents of the project root, `.ssh-pool` or `.codex` can invalidate the authorization; call `prepare_ssh` again to obtain a new temporary session.

To configure project targets separately, run `.venv/bin/python cli.py config --project "/path/to/project"` from the source root. After updating the source, reinstall dependencies in the original directory and reload the client. Moving or deleting the source directory invalidates existing registrations.

## Quick install

The methods below copy the program to a standalone directory and merge client configuration directly, so the source does not need to be kept after installation.

If you already have the source or an extracted package, run `bash install.sh` in that directory. Requires Bash, Python 3.11+ (with venv and pip) and `/usr/bin/ssh`; the first installation downloads Python dependencies. Set `PYTHON` to choose the interpreter. No sudo and no target IP input are required. To have an Agent install it for you, copy the [project-local or global installation prompts](../AGENT_INSTALL.md) directly.

Once the public repository's default branch contains the install script, you can run the following command from the target project directory. The online entry point requires curl and Git and shallow-clones the default branch into a temporary directory. Use it only when you trust the source; to review or pin a version, download the source first and run the local script.

```bash
curl -fsSL https://raw.githubusercontent.com/zfxmnb/ssh_pool_mcp/HEAD/install.sh | bash
```

The wizard defaults to a project-local installation. After choosing scope, project path and clients, enter `y` to confirm. Press Enter to cancel the final write. Non-interactive runs must specify scope and clients explicitly; the usages below are independent.

```bash
# Run from the package directory and replace the project path with a real path
bash install.sh --scope local --project "/path/to/project" --agents codex --dry-run
bash install.sh --scope local --project "/path/to/project" --agents codex --yes

# Multiple clients for the current user share one installation
bash install.sh --scope global --agents codex,claude,cursor --yes

# Run the online entry point from the current project directory; pass arguments after bash -s --
curl -fsSL https://raw.githubusercontent.com/zfxmnb/ssh_pool_mcp/HEAD/install.sh | bash -s -- --scope local --project "$PWD" --agents codex --yes
```

| Scope | Program, configuration backups and standalone virtual environment | Behavior |
| --- | --- | --- |
| `local` | `.ssh-pool/runtime/` in the project | Writes only this project's client registrations; uses `--workspace` bound to the existing project root, defaulting to the current directory |
| `global` | `~/.local/share/ssh-pool-mcp/` | Writes only the current user's client registrations; finds the inventory at startup based on the working directory provided by the client |

The same installation directory shares one pool. Local installations in different projects each have an independent pool and concurrency limits. Choose global installation to share limits across projects. Install only in trusted projects: anyone who can write to the project can also modify the locally installed program. Do not commit registration files containing local absolute paths; the runtime directory includes its own Git ignore rules.

| Client option | Project level | Default user-level path |
| --- | --- | --- |
| [codex](https://developers.openai.com/codex/mcp/) | `.codex/config.toml` | `~/.codex/config.toml` |
| [claude](https://code.claude.com/docs/en/mcp) | `.mcp.json` | `~/.claude.json` |
| [cursor](https://cursor.com/guides/coding-agent-mcp) | `.cursor/mcp.json` | `~/.cursor/mcp.json` |
| [gemini](https://geminicli.com/docs/tools/mcp-server/) | `.gemini/settings.json` | `~/.gemini/settings.json` |
| [copilot](https://docs.github.com/en/copilot/how-tos/copilot-cli/customize-copilot/add-mcp-servers) (CLI) | `.mcp.json` | `~/.copilot/mcp-config.json` |
| [opencode](https://opencode.ai/docs/config) | `opencode.json` | `~/.config/opencode/opencode.json` |
| [antigravity](https://antigravity.google/docs/mcp/) | `.agents/mcp_config.json` | `~/.gemini/config/mcp_config.json` |

`--agents all` selects all of them. Claude and Copilot CLI share the project file. When using custom client configuration directories, verify the preview paths first. Conflicts are checked before installation: a different configuration under the same name is not overwritten, and Agent rules, target inventories and SSH credentials are not modified. Existing files are backed up under `backup-*` in the runtime directory and may contain sensitive information; do not share them. Failed configuration writes attempt rollback, while the prepared program directory is kept for retrying. The same version can be run repeatedly and clients can be added; installation stops if an existing program version differs.

After reloading the client, call `list_targets`. Without an inventory it should return `needs_input` and mention `prepare_ssh`. This step does not connect to hosts.

## Save SSH targets in chat

| Say to the Agent | Behavior |
| --- | --- |
| "Connect temporarily to 192.0.2.10 as deploy to check disk usage, without saving." | When the project has no inventory, `prepare_ssh` immediately creates a 30-minute temporary authorization without a confirmation dialog. |
| "Save the temporary target from this session to the current project." | `save_target(session_id=...)` reads the target from the still-valid temporary authorization for this chat and writes it to the project immediately. |
| "Save 192.0.2.10, user deploy, port 2222, directory /srv/app to the current project; do not connect yet." | `save_target` saves the given parameters directly without connecting or initializing first. |
| "Save this host as a target shared across projects for the current user." | `save_target` explicitly uses `scope="global"` and writes to the current user's shared inventory immediately. |

**Save scope is independent of installation scope.** Even with a global installation, targets are saved to the current project's `.ssh-pool/targets.toml` by default. Check the absolute path returned by `save_target`, especially when the client chooses its own startup directory. To prevent accidental writes, the project root cannot be the user's home directory or the filesystem root.

- The shared inventory lives at `~/.ssh-pool/shared.toml`. Other projects for the same user must explicitly call `list_targets(scope="global")` and `ssh_exec(..., scope="global")`. Default calls use only the project inventory and neither merge nor fall back automatically. A server started explicitly with `--project` permits only the project inventory.
- Direct saves pass `ip` and optional `user`, `port`, `cwd`, defaulting to `root`, `22` and `~/`. Converting a temporary session passes only the temporary `session_id` and an optional scope; target parameters cannot be changed at the same time. Saves write immediately without a confirmation dialog. Saving records only connection parameters and never writes passwords, private keys, session IDs or temporary tokens.
- After saving, subsequent sessions in that scope can use the targets directly without requesting temporary authorization again. Use this only in trusted workspaces and watch whether the project inventory might be committed to version control. Saving the same configuration again returns `unchanged`. To change the directory or remove a target, edit the corresponding inventory. Remove the inventory file when deleting its last entry. Closing a session does not delete saved targets.
- Saves take effect immediately. Subsequent execution uses the returned `session_id` and `scope`. Saving alone never establishes an SSH connection. Once a project inventory takes effect, temporary authorizations for that project become invalid and temporary connections outside the inventory are no longer accepted. The shared inventory does not affect temporary authorizations. Existing connections continue to be reclaimed by idle timeout.
- Users of a standalone quick installation upgrading from a previous version should re-run the new `install.sh` with the original scope and clients, then reload the client. If an old pool process is still running, wait for it to exit idle before it can handle the new shared scope.

## Configure SSH targets only

The `ssh-pool config` command below is available after a quick installation. In source mode, run `.venv/bin/python cli.py config --project "/path/to/project"` from the source root. This command only maintains the project's `.ssh-pool/targets.toml`; it does not modify client registrations, Agent instructions, `~/.ssh/config` or keys, and does not connect to remote hosts. Users of a previous quick installation can re-run `install.sh` with the new package, original scope and clients to install the command. The installer backs up and upgrades matching old scripts; it stops on a conflicting command name or a modified script.

For a local installation, run the following from the project root. Even when invoked from another directory, the target inventory is written back to the installation project.

```bash
# Interactive prompts, enter y to confirm, press Enter to cancel
./.ssh-pool/ssh-pool config

# Specify only the IP; use root, 22 and ~/ directly
./.ssh-pool/ssh-pool config --ip 192.0.2.10

# Specify each field explicitly; use single quotes when the directory contains ~
./.ssh-pool/ssh-pool config --ip 192.0.2.11 --user deploy --port 2222 --cwd '~/app'
```

A global installation writes to the current directory by default, or an existing project root can be specified with `--project`. If `~/.local/bin` is not on PATH, use `~/.local/bin/ssh-pool` directly.

```bash
ssh-pool config
ssh-pool config --project "/path/to/project" --ip 192.0.2.10
```

- Without `--ip`, an interactive wizard prompts for missing parameters. With `--ip`, the target is written directly and `--yes` is not needed. IPv4 and IPv6 are supported.
- Different IPs, usernames or ports are appended as new targets. Identical targets are not written twice. If only the remote directory differs, a conflict is reported; inspect and edit the inventory manually.
- A legacy `.codex/ssh-targets.toml` is migrated to the new path when detected. The command stops when the two inventories conflict.
- After first creation, call `list_targets` to verify the target. A global server looks up the inventory based on its startup directory; `--project` only selects the write location for this invocation. With `--workspace` from a local installation, deleting the inventory restores temporary guidance. For projects that must forbid operations when the inventory is missing, use the fixed project setup below.

## Temporary connections without project initialization

After registering by any method above, reload the client or start a new session. For example: "Connect over SSH to 192.0.2.10 as user deploy and check disk usage." The Agent recognizes the intent from tool descriptions; MCP does not listen to chat. If it does not call the tool automatically, say "use ssh_pool's prepare_ssh for a temporary connection".

1. When `--project` is not used and the workspace has neither the new nor the legacy inventory, `list_targets` returns guidance. The Agent collects the target IP, user, port and initial directory from the current conversation and asks for missing details in chat. Defaults are root, 22 and ~/.
2. `prepare_ssh` creates the temporary authorization immediately without a confirmation dialog when the target and intent are explicit. No password or private key needs to be passed.
3. A random session_id is returned and must be passed to `ssh_exec`. The SSH connection is established only on first execution. Temporary targets are kept in memory only and never written to project files. Each authorization lasts at most 30 minutes and does not renew automatically. Each authorization occupies one local pipe and one Broker request slot.
4. The authorization is revoked on `close_session`, expiry, or when the MCP process disconnects. Already executed remote commands are not rolled back. When the client provides a threadId, chat ownership is verified; otherwise it relies on the random session_id within the same MCP process, so do not share it across chats. Closing the chat UI does not necessarily mean the MCP process has exited.

When `--project` is passed explicitly, only the project inventory is used. If the client starts a global service from another directory, the current directory MCP sees may differ from the project opened in the editor. For workspaces that must strictly use a specified inventory, use project-scoped registration below.

## Fixed project setup

If you need an initial inventory and strict project mode, install dependencies first using the setup steps in [source installation](#register-manually-with-agent-native-commands), skip native registration, and run the initialization wizard directly. With a virtual environment, replace `python3` with `.venv/bin/python`. Initialization records absolute paths to the interpreter and tools, so keep the installation directory afterward.

```bash
python3 init_project.py
```

Enter the target IP first; other fields can be accepted with Enter. With `192.0.2.10` as an example, the wizard defaults to `./targets/192.0.2.10` under the current directory, SSH user `root`, port `22` and remote working directory `~/`. Client selection accepts numbers, names or `all`, separated by commas; Enter uses the detected commands (detecting `code` preselects Copilot but does not mean the extension is installed). Review the summary and enter `y` to create the default directory and write configuration, or press Enter to cancel. Another existing project directory can also be specified.

When only a project path is passed, the wizard prompts for the remaining information. The following are three independent non-interactive usages: creating a target, upgrading an existing project, and compatibility with old scripts (configure Codex only). `--agents` only adds or updates the selected clients and does not remove other configuration.

```bash
python3 init_project.py --ip 192.0.2.10 --agents codex,claude,cursor
python3 init_project.py ./targets/192.0.2.10 --upgrade --agents all
python3 init_project.py "/path/to/project" \
  --ip 192.0.2.10 --user agent --port 22 --cwd "/srv/app"
```

Neither initialization nor upgrade connects to hosts. All clients share the same target inventory, installation directory and connection pool. When opening the project for the first time, review the project and MCP server as prompted by the client. Configuration contains local absolute paths and must be reconfigured after moving machines.

| --agents name | Project-level configuration |
| --- | --- |
| codex | `.codex/config.toml` |
| claude, copilot | Shared `.mcp.json`, for Claude Code and newer VS Code Copilot |
| cursor | `.cursor/mcp.json` |
| gemini | `.gemini/settings.json` |
| opencode | `opencode.json`, or keeps using `opencode.jsonc` when it already exists |
| antigravity | `.agents/mcp_config.json`, preselected when `agy` or `antigravity` is detected |

For an existing project, add [Antigravity](https://antigravity.google/docs/mcp/) separately with `python3 init_project.py ./targets/192.0.2.10 --upgrade --agents antigravity`. Open the target project directory in Antigravity, trust the workspace, and use the existing `AGENTS.md`. Start a new session and call `ssh_pool`'s `list_targets` to verify loading. The terminal command `agy mcp list` manages global configuration and may not show workspace servers.

Initialization merges other MCP registrations and stops before writing files on a same-name registration conflict or non-strict JSON (such as comments or trailing commas). Configuration files are staged in the same directory first and replaced atomically one by one. On write errors it attempts to restore original files, permissions and newly created directories; if restoration fails, backup paths are reported. Cross-file rollback is not guaranteed after power loss or forced termination of the initialization process. Custom content in `AGENTS.md` is preserved, and `CLAUDE.md` and `GEMINI.md` are generated according to the selection. Later updates replace only instructions within the ssh_pool markers, and legacy untouched generated instructions are converted automatically.

`.ssh-pool/targets.toml` is an editable project target inventory. Reads prefer the new path and fall back to legacy `.codex/ssh-targets.toml` when absent. Upgrading or adding a target migrates the legacy inventory, deleting the old file only after confirming the new file was written successfully. The command stops when the two inventories conflict. Only regular files of at most 1 MiB are accepted; symlinks are rejected. Each host corresponds to one table.

```toml
[[targets]]
ip = "192.0.2.10"
user = "agent"
port = 22
cwd = "/srv/app"
```

`ip` is an IPv4 or IPv6 literal, `port` defaults to 22, and `cwd` is optional and can be an absolute path or a path starting with `~/`. `~/` is resolved by the remote host as the SSH login user's home directory. When an IP has multiple accounts or ports, calls must select a unique target. The inventory records only connection information, never passwords or private keys. Enable it only in trusted projects; anyone with project write permission can modify the inventory. Permissions are determined by the remote account, and `cwd` does not restrict accessible paths.

## First connection

Verify the host fingerprint through a trusted channel. Verify key login and known-hosts entries with system SSH; run the example commands in this tool's directory.

```bash
/usr/bin/ssh -F ./ssh_config -p 22 agent@192.0.2.10 'id -un'
/usr/bin/ssh -F ./ssh_config -o BatchMode=yes -o StrictHostKeyChecking=yes -p 22 agent@192.0.2.10 'pwd'
```

The tool's ssh_config includes the user's `~/.ssh/config` by default and does not include system `/etc/ssh/ssh_config` automatically. Configure `IdentityFile` for the IP or use ssh-agent. The pool inherits `SSH_AUTH_SOCK` from its first start and disables agent forwarding and port forwarding. The MCP runtime environment must allow subprocesses, Unix sockets and network access to targets.

Open the trusted project root in the client and start a new session; first say "use ssh_pool to list this project's targets without connecting". After confirming the target, you can say "use ssh_pool to run pwd twice on the specified target and report master_pid and reused". When the master connection is healthy and not reclaimed, both PIDs should match and the second `reused` should be true.

## Calls and scheduling

- `list_targets()` returns project targets, the `client_id` declared in the MCP handshake, and a `session_id`. Prefer `_meta.threadId`; overly long or special-character IDs are mapped to a stable digest. When the thread ID is missing, each query produces a new ID. Save the first returned ID for each chat and pass it explicitly to `ssh_exec` afterward. Client names and session IDs are used only for scheduling, not for authentication.
- `open_session()` allocates a new independent ID on demand and establishes the SSH connection only on first execution. `session_status(session_id)` shows idle, busy and queued counts for that project and client plus per-connection `shell` and `shell_path`. `close_session(session_id)` releases only idle connections and does not cancel executing or queued commands. Reusing the same ID rebuilds connections on demand.
- `ssh_exec(ip, command, session_id?, user?, port?, cwd?, timeout_s?, scope?)` uses an independent shell with no TTY and no interactive stdin. When a connection is established, the remote shell is probed and recorded as `posix`, `powershell` or `cmd`; subsequent commands are wrapped for that shell and returned with `shell` and `shell_path`. `cwd` overrides the default directory from the inventory. Put steps that share variables into one command. Native file tools still operate locally.
- The absolute project path, client name, session, normalized IP, user and port jointly determine connection reuse. Requests with the same key execute serially. Each IP shares its own limit; different IPs are scheduled separately. Executable requests receive slots in arrival order, and when the same session is busy, other requests may use idle slots.
- At the limit, disconnected connections are cleaned first, then the least-recently-used idle connection is evicted; wait for the old master process to exit before creating a new connection. If all are busy, wait for any release. Closing connections still count toward the connection limit, and queue limits include waiting for locks and eviction time. Targets are rechecked on enqueue, before connecting and before dispatch; inventory changes cannot terminate already dispatched commands. Each running command has its own short-lived ssh client, and a missing master prevents the client from connecting directly.
- `pool.toml` defaults to 4 master connections per IP, 64 waiting slots, a maximum queue time of 60 seconds and a 600-second idle timeout. Globally there are at most 32 master connections (`max_connections`) and 128 concurrently handled requests (`max_requests`), including queued and status queries. Once the global limit is reached, new connections or requests are rejected quickly; existing idle master connections can be released with `close_session`. The manager process exits after 30 seconds with no connections and requests. Parameters are read when the manager process starts; after changing them, wait for it to exit idle before they take effect.
- Commands default to 60 seconds and are capped at 300 seconds, including output reads. A timeout adds a short process cleanup period. stdout and stderr each retain the first 64 KiB while continuing to read and marking truncation. Check `exit_code` in addition to `completed`. Negative exit codes from signals received by the local SSH process and 255 are both treated as `unknown` and discard the connection. `queue_timeout` and `connect_timeout` mean the command was not executed. Timeouts, cancellation or disconnects do not guarantee remote process termination; verify results before deciding whether to retry.
- Multiple MCP processes coordinate Broker startup through a file lock. Each master connection has a local Python supervisor process; if the Broker exits unexpectedly, the supervisor detects EOF on a pipe and cleans up the SSH child processes it holds. `master_pid` remains the SSH process ID. If the supervisor itself is forcibly killed, cleanup is not guaranteed.

## Tests

```bash
python3 -m unittest discover -s tests -v
python3 -m pip install asyncssh==2.24.2
python3 tests/loopback.py
```

AsyncSSH is for tests only. Loopback tests use temporary host keys, temporary projects, three independent MCP instances and real OpenSSH; the server returns test data only. They do not verify the actual target's authentication, shell or network.

[Codex MCP configuration](https://developers.openai.com/codex/mcp/) · [Project instructions](https://developers.openai.com/codex/guides/agents-md/) · [OpenSSH multiplexing options](https://man.openbsd.org/ssh_config.5)
