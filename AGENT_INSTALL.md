# SSH Pool MCP quick installation prompts

Choose one prompt below and send it to an Agent. By default only the current client is wired up. To include several clients, append "only wire up codex,claude,cursor" to the end of the prompt. Installation can use a local source directory or an extracted package path.

## Use an existing source directory

```text
Register the long-lived ssh_pool_mcp source directory I provided and run its server.py directly. Wire up only the current Agent, scoped to the current working project by default. Confirm the absolute source path SRC, the project root PROJECT and the client name AGENT, and do not treat the download directory as the target project. Do not use a temporary clone directory.
First run bash "$SRC/install.sh" --source --scope local --project "$PROJECT" --agents "$AGENT" --dry-run. If I explicitly request a user-level installation, use --scope global and omit --project. Inspect the commands, write paths and virtual environment in the preview, then replace --dry-run with --yes to execute. Stop and report on a name conflict or if the client refuses. Do not modify SSH credentials, initialize targets or log in to hosts. Verify that the registration points to .venv/bin/python and server.py in the source directory, and after the client reloads verify with list_targets only.
```

## Project-local installation

```text
Install zfxmnb/ssh_pool_mcp only into the current working project and wire up the Agent I am using. Determine the target project root and save it as PROJECT, then locate the installation script; do not treat the download directory as the target project.
Prefer the local source or package I provided. If none is available, shallow-clone https://github.com/zfxmnb/ssh_pool_mcp.git into a temporary directory. Inspect install.sh, install.py and the dependencies to verify the source. If the project or client cannot be determined, ask me first.
Map the current client to codex, claude, cursor, gemini, copilot, opencode or antigravity and save it as AGENT. Using the same source, first run bash "$SRC/install.sh" --scope local --project "$PROJECT" --agents "$AGENT" --dry-run to confirm changes stay inside the project, then replace --dry-run with --yes. SRC is the absolute path to the source.
Do not modify user-level configuration, global rules or SSH credentials, do not use sudo, and do not initialize targets or connect to hosts. Report name conflicts first instead of overwriting. Verify the project MCP registration, interpreter and server.py path, and when the client can load, call only list_targets. Report the installation location, changes and verification result, and mention if the client needs to be reloaded.
```

## Global installation

```text
Install zfxmnb/ssh_pool_mcp globally for the current system user and wire up the Agent I am using so new projects can use temporary SSH guidance without initialization.
Prefer the local source or package I provided. If none is available, shallow-clone https://github.com/zfxmnb/ssh_pool_mcp.git into a temporary directory. Inspect install.sh, install.py and the dependencies to verify the source, and save the absolute source path as SRC.
Map the current client to codex, claude, cursor, gemini, copilot, opencode or antigravity and save it as AGENT. Ask me first if it cannot be determined. First run bash "$SRC/install.sh" --scope global --agents "$AGENT" --dry-run to confirm that only the current user's program directory and the selected client configurations are involved, then use the same source and replace --dry-run with --yes.
Keep other MCP servers, project files and global rules, do not use sudo, do not modify SSH credentials, and do not initialize targets or connect to hosts. Report name conflicts first instead of overwriting. Verify the user-level MCP registration, interpreter and server.py path, and when the client can load, call only list_targets. Report the installation location, backups, changes and verification result, and mention if the client needs to be reloaded.
```

## Verify after reload

```text
Call only ssh_pool's list_targets without connecting to hosts. If there is no target inventory, confirm whether it returns needs_input and offers prepare_ssh. When an inventory exists, report only the number of targets and do not show IPs, credentials or configuration file contents.
```
