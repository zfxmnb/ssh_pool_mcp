# SSH Pool MCP

让 AI Agent 通过 SSH 在远程主机执行命令，按项目和会话复用连接。支持 Codex、Claude Code、Cursor、Gemini CLI、Copilot CLI、OpenCode 和 Antigravity。

## 使用场景

- **管理小内存服务器**。Agent 在本机运行，通过 SSH 查看日志、执行测试或部署命令，减少服务器运行 Agent 所需的内存开销。
- **减少服务器上的 Agent 凭据暴露面**。Agent 和本地配置留在本机，命令通过指定 SSH 账号执行。应为账号配置适当权限并审查执行的命令。
- **隔离环境工作流**。在 Docker 或虚拟机中运行 Claude Code，再通过 SSH 操作工作主机。Linux 容器安装或容器到宿主机 MCP 的桥接不由安装器提供，需要自行配置通道、网络与 SSH 凭据。

## 工作方式

```text
本机 Agent → ssh_pool MCP → 本机连接池 → SSH → 目标主机
```

安装时无需填写目标 IP，MCP 客户端按配置启动服务。聊天中可以临时授权目标，也可以保存项目目标或跨项目共享目标。

## 前置条件

- macOS 或 WSL 2 中的 Ubuntu、Bash、Python 3.11+（含 venv 和 pip）以及 `/usr/bin/ssh`。首次安装需要下载 Python 依赖。
- 服务依赖 Unix 文件锁、Unix 套接字和 OpenSSH 连接复用；Windows 客户端通过 WSL 启动服务。
- 安装器在确认安装后创建或检查虚拟环境，并从 `requirements.txt` 安装运行依赖；`--dry-run` 只预览，不安装依赖。
- MCP 运行环境允许创建子进程和 Unix 套接字，并能访问目标主机。远端需要 SSH 和 POSIX `sh`。
- 使用密钥或 ssh-agent 登录，通过可信渠道核对主机指纹。

### Windows 与 WSL

Windows 客户端可通过 WSL 2 中的 Ubuntu 启动 MCP。Ubuntu 中需要 Python 3.11+、`python3-venv`、pip、OpenSSH 客户端和网络访问。首次配置可执行 `sudo apt update && sudo apt install python3 python3-venv openssh-client`。服务仍在 WSL 内运行，Windows 原生服务不受支持。

首次准备环境：在 Windows PowerShell 中运行 `wsl --install -d Ubuntu`，按提示重启 Windows（如有要求），然后用 `wsl -d Ubuntu` 完成发行版的首次用户设置。用 `wsl --list --verbose` 确认 Ubuntu 已安装并使用 WSL 2。在 Ubuntu 终端中运行上述 `apt` 命令，并用 `python3 --version` 确认版本。Windows 端也需要安装 Python 3.11+；在 PowerShell 中用 `python --version` 检查，若 `python` 不可用，请安装 Python 并确保其在 PATH 中。安装 WSL 可能需要 Windows 管理员权限和虚拟化支持。

Windows 和 Linux 虚拟环境不能共用。Windows 安装器使用 WSL 用户目录中的独立环境，可以与 Windows 客户端共用此源码目录。若客户端本身也在 WSL 内运行，则按下方 macOS/Bash 源码安装方式使用单独的 Linux 源码目录。

SSH 使用运行 MCP 的 Linux 用户的 `~/.ssh/config`、`known_hosts` 和密钥或 `SSH_AUTH_SOCK`。Windows SSH agent 和密钥不会自动出现在 WSL 中；可在 WSL 内安全地配置密钥和 agent，或自行配置经过验证的 agent 桥接。通过可信渠道核对目标主机指纹，确保 MCP 进程能访问相应 agent。默认的临时授权方式需要客户端支持 MCP 表单；macOS 对话框在 WSL 不可用。

Windows 安装器为 Antigravity 注册 `--approval windows`，使用 Windows 本机确认窗口授权临时连接或保存目标；只有明确选择“是”才会授权。其他客户端默认使用 MCP 表单。WSL 必须能访问 Windows PowerShell，且需要交互式 Windows 桌面；如果窗口不可用，授权会失败。对已有 Antigravity 注册，需将 `--approval`、`windows` 加到服务启动参数末尾并重新加载客户端。

如需复用已有密钥对，可将私钥安全复制到该 Linux 用户的 `~/.ssh/`，限制目录权限为 `700`、私钥权限为 `600`，并在 WSL 的 SSH 配置中指定 `IdentityFile`；不要覆盖已有密钥。私钥有口令时，应使用 WSL 的 ssh-agent 解锁，因为 MCP 使用非交互式 SSH。也可通过合适的 agent 桥接避免复制私钥。Windows 与 WSL 的 `known_hosts` 各自独立。

## 快速开始

### Windows 客户端（WSL）

在 Windows PowerShell 的源码目录中执行（Python 3.11+）：

```powershell
python .\install_windows.py --project "D:\Code\你的项目" --agents codex --dry-run
python .\install_windows.py --project "D:\Code\你的项目" --agents codex --yes
```

默认使用 `Ubuntu` 发行版，可通过 `--distro` 指定其他已安装发行版。安装器将依赖安装到 WSL 用户目录，注册项目级 Windows 客户端配置；重新加载客户端后调用 `list_targets` 验证。源码和项目需要能通过 `wslpath` 从该发行版访问；保持源码目录原位。当前 Windows 安装器只支持项目级注册。

将 `--project` 替换为**实际要使用 MCP 的现有项目目录**，将 `--agents codex` 改为所用客户端。可选值为 `codex`、`claude`、`cursor`、`gemini`、`copilot`、`opencode`、`antigravity` 或 `all`。预览也需要 WSL 已安装且可启动，但不会安装依赖或写入注册配置。使用 `--wsl-user administrator` 可指定安装和运行 MCP 的 WSL 用户；不指定时使用发行版默认用户，如变更默认用户，需重新核对虚拟环境和 SSH 配置。

### macOS / WSL 内客户端

在下载的源码目录执行，交互选择范围和客户端。

```bash
bash install.sh --source
```

也可以指定参数。

```bash
# 当前用户的多个项目使用
bash install.sh --source --scope global --agents codex,claude --yes

# 仅为指定项目注册
bash install.sh --source --scope local --project "/path/to/project" --agents codex,claude --yes

# 预览，不写入配置
bash install.sh --source --scope local --project "/path/to/project" --agents codex --dry-run
```

源码安装会创建 `.venv`，注册使用源码绝对路径，请保留源码目录。`--agents` 支持 `codex`、`claude`、`cursor`、`gemini`、`copilot`、`opencode`、`antigravity` 和 `all`。可用时优先调用客户端原生命令，其余合并客户端配置文件。

重新加载客户端或新建会话，然后在聊天中输入。

```text
使用 ssh_pool 临时连接 192.0.2.10，用户名 deploy，查看磁盘使用情况。
只用于本次会话，不保存目标配置。
```

Agent 可先调用 `list_targets`，项目没有清单时调用 `prepare_ssh` 申请授权。确认后首次执行命令才建立 SSH 连接。临时授权最长 30 分钟。若未自动调用，可明确要求使用 `ssh_pool`。

macOS 或 WSL 内客户端让 Agent 协助安装时，可使用 [Agent 安装提示词](AGENT_INSTALL.md)；该文件目前不适用于 Windows 客户端的 WSL 桥接安装。

## 安装选项

本节 Bash 命令适用于 macOS 或直接运行在 WSL 内的客户端；Windows 原生客户端请使用上面的 PowerShell 安装器。

### 独立安装

此方式将程序复制到独立目录，安装完成后可移除源码。

```bash
# 在源码或解压目录中运行交互向导
bash install.sh

# 当前项目
bash install.sh --scope local --project "/path/to/project" --agents codex --yes

# 当前用户
bash install.sh --scope global --agents codex,claude --yes
```

局部安装位于项目 `.ssh-pool/runtime/`，全局安装位于 `~/.local/share/ssh-pool-mcp/`。不同安装目录有独立连接池。全局服务按客户端启动时的工作目录查找项目清单。

也可使用在线入口。请先确认来源，需审阅或固定版本时先下载源码。

```bash
curl -fsSL https://raw.githubusercontent.com/zfxmnb/ssh_pool_mcp/HEAD/install.sh | bash
```

### 使用 Agent 原生命令

在源码目录执行，按需选择客户端。

```bash
SRC="$(pwd -P)"
python3 -m venv "$SRC/.venv"
"$SRC/.venv/bin/python" -m pip install -r "$SRC/requirements.txt"

codex mcp add ssh_pool -- "$SRC/.venv/bin/python" "$SRC/server.py"
claude mcp add --scope user --transport stdio ssh_pool -- "$SRC/.venv/bin/python" "$SRC/server.py"
```

手动注册 Codex 后，可在 `[mcp_servers.ssh_pool]` 添加 `tool_timeout_sec = 480` 和 `env_vars = ["SSH_AUTH_SOCK"]`。源码安装脚本为新建的 Codex 用户级注册补充缺失设置，已有设置保留。更多客户端和项目级注册方式见 [安装与配置参考](docs/reference.md)。

## 配置 SSH 目标

SSH 目标分为三种，MCP 安装为全局还是项目级与目标的保存范围是两回事：

| 类型 | 含义和作用 | 使用方式 |
| --- | --- | --- |
| 项目配置 | 将目标持久保存在当前项目的 `.ssh-pool/targets.toml`，供该项目后续会话使用。 | 默认范围 `scope="project"`；明确要求保存时使用 `save_target`。 |
| 共享配置 | 将目标持久保存在运行 MCP 的用户的 `~/.ssh-pool/shared.toml`，供其不同项目使用。WSL 下指 Linux 用户的家目录。 | 明确要求共享后使用 `scope="global"` 保存；查询和执行也须显式传入 `scope="global"`。 |
| 临时配置 | 临时授权指定目标，不写入目标清单，适合只在当前会话使用。 | 项目没有清单且不是严格项目模式时，获得授权后使用返回的临时 `session_id`。授权最长 30 分钟，关闭会话或断开时可提前撤销。 |

项目与共享清单不会互相自动回退；若范围或目标不明确，应先向用户确认。严格 `--project` 模式只允许项目配置，不提供共享范围或临时授权。保存或授权目标不会立即建立 SSH 连接。

### 在聊天中保存

```text
把 192.0.2.10 保存到当前项目，用户名 deploy，端口 2222，远程目录 /srv/app。
先不要连接。
```

Agent 使用 `save_target` 发起确认，确认后写入 `.ssh-pool/targets.toml`。默认用户 `root`、端口 `22`、远程目录 `~/`。也可以要求保存刚刚使用的临时目标。

需要跨项目共享时，请明确要求保存到当前用户的共享目标。共享清单位于 `~/.ssh-pool/shared.toml`，查询和执行时须显式指定 `scope="global"`。默认只使用项目清单，不自动回退。安装范围与目标保存范围分别决定。

### 通过命令配置

以下命令适用于 macOS 或 WSL 内的源码/独立安装。Windows 客户端的 WSL 安装可优先在聊天中使用 `save_target`；不要用 Windows `.venv` 执行这些 Linux 命令。

```bash
# 源码安装，交互填写
.venv/bin/python cli.py config --project "/path/to/project"

# 源码安装，直接写入
.venv/bin/python cli.py config --project "/path/to/project" \
  --ip 192.0.2.10 --user deploy --port 2222 --cwd '/srv/app'

# 独立局部安装，在项目根目录运行
./.ssh-pool/ssh-pool config --ip 192.0.2.10

# 独立全局安装
ssh-pool config --project "/path/to/project" --ip 192.0.2.10
```

不传 `--ip` 时进入交互向导，传入时直接写入。旧版 `.codex/ssh-targets.toml` 会迁移到新路径，两份清单内容冲突时停止。

也可编辑清单。

```toml
[[targets]]
ip = "192.0.2.10"
user = "deploy"
port = 2222
cwd = "/srv/app"
```

支持 IPv4、IPv6。`cwd` 可省略，或使用绝对路径、`~/` 开头的路径。同 IP 存在多个账号或端口时，调用时需要指定到唯一目标。

### 初始化严格项目模式

需要同时创建项目清单、客户端注册和 Agent 项目指引时，macOS 或 WSL 内客户端可使用初始化向导。不要用此向导覆盖 Windows 客户端的 WSL 桥接注册。

```bash
.venv/bin/python init_project.py

.venv/bin/python init_project.py "/path/to/project" \
  --ip 192.0.2.10 --user deploy --port 2222 --cwd '/srv/app' --agents codex,claude
```

向导默认目录为 `./targets/<ip>`，必要时会创建目录。初始化使用 `--project`，只允许项目清单。普通局部安装使用 `--workspace`，没有清单时支持临时引导。

## 首次连接和使用

通过可信渠道核对主机指纹后，在运行 MCP 的环境中进入源码目录验证 SSH 登录。Windows 客户端的 WSL 安装需在同一发行版、同一 Linux 用户下执行这些命令。

```bash
/usr/bin/ssh -F ./ssh_config -p 2222 deploy@192.0.2.10 'id -un'
/usr/bin/ssh -F ./ssh_config -o BatchMode=yes -o StrictHostKeyChecking=yes \
  -p 2222 deploy@192.0.2.10 'pwd'
```

项目的 `ssh_config` 包含用户的 `~/.ssh/config`。请为目标配置密钥或使用 ssh-agent。

```text
用 ssh_pool 列出当前项目的 SSH 目标，不要连接。
使用项目目标 192.0.2.10 执行两次 pwd，并报告连接是否复用。
使用共享目标 192.0.2.11 查看磁盘空间，明确使用 global 范围。
```

| MCP 工具 | 用途 |
| --- | --- |
| `list_targets` | 查询目标并获取会话 ID |
| `prepare_ssh` | 项目无清单时申请临时授权 |
| `request_local_approval` | 用户明确要求重新确认后，启动本机桌面确认 |
| `check_local_approval` | 查询桌面确认状态，并在同意后领取一次临时会话 |
| `save_target` | 确认后保存项目或共享目标 |
| `open_session` | 创建独立会话 |
| `ssh_exec` | 在指定主机执行命令 |
| `session_status`、`close_session` | 查看状态或释放会话连接 |

每条命令使用独立远程 shell。需要共享变量的步骤放在同一条命令中，本地文件工具仍操作本地文件。检查执行结果的 `status`、`exit_code` 和截断标记。超时或断线时远端状态可能未知，核实后再决定是否重试。

如果 MCP 确认表单取消或不可用，Agent 应停止操作；只有用户明确要求重新确认后，才可调用 `request_local_approval` 显示 Windows/WSL 或 macOS 本机确认窗口，再用 `check_local_approval` 查询结果。窗口确认本身不连接 SSH；只有明确同意且在两分钟内查询成功，才会创建临时授权。拒绝、取消、超时或窗口不可用均不会授权；不能自动重试。请求绑定发起它的 MCP 连接、客户端和客户端提供的会话标识；如果客户端不提供会话标识，同一 MCP 连接内无法额外区分聊天。当前窗口方式需要交互式桌面，不提供无头终端确认。

特殊情况下可以在 MCP 服务启动参数中加入 `--allow-direct-authorization`，重启客户端后启用 `authorize_ssh_direct` 工具。该工具不显示确认窗口，直接为指定目标创建临时会话；它不会保存目标或立即连接，授权仍受现有会话范围和有效期约束。**启用后，客户端可直接调用该工具，服务端无法验证请求是否来自用户本人。** 默认不启用，严格 `--project` 模式不提供；仅在信任客户端及其运行环境时使用，不再需要时移除参数并重启。取消或拒绝后不会自动调用该工具。

## 连接池和安全

默认每 IP 最多 4 条 SSH 主连接，空闲 600 秒后回收，全局最多 32 条。可在 `pool.toml` 调整，修改后需等待旧连接池退出或重启后生效。

SSH 账号权限决定远端可执行的操作，`cwd` 不限制可访问路径。只在可信项目中使用，核对目标和命令，避免提交敏感配置。临时授权期间，项目根目录、`.ssh-pool` 或 `.codex` 目录变化可能触发重新授权。

## 测试

在 macOS 或 WSL 的源码安装环境中执行：

```bash
.venv/bin/python -m unittest discover -s tests -v

# 可选的本机 SSH 回环测试
.venv/bin/python -m pip install asyncssh==2.24.2
.venv/bin/python tests/loopback.py
```

回环测试使用临时密钥和本机 OpenSSH，实际主机的网络与认证仍需单独验证。

## 配置 SSH 公钥认证

在运行 MCP 的 macOS 或 WSL 用户环境中执行。将 `192.0.2.10`、`deploy` 和 `2222` 替换成目标 IP、用户和端口；首次安装公钥需要目标账号已有可用的登录方式。

**1. 生成密钥**

```bash
ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519
```

若已有该密钥，可直接使用现有公钥，不要覆盖。私钥留在本机，勿提交或发送给他人。建议设置私钥口令；为让 MCP 非交互登录，需将加密私钥加载到 MCP 能访问的 `ssh-agent`。

**2. 安装公钥**

先通过可信渠道核对目标主机指纹。运行下面的命令安装公钥，按提示确认指纹并使用目标账号现有的登录方式（可能需要输入密码）：

```bash
ssh-copy-id -i ~/.ssh/id_ed25519.pub -p 2222 deploy@192.0.2.10
```

如果无法登录，请管理员将 `.pub` 公钥内容加入目标账号的 `~/.ssh/authorized_keys`。

若系统缺少 `ssh-copy-id`，Ubuntu 可安装 `openssh-client`；macOS 可通过 Homebrew 安装 `openssh` 并确保其命令在 PATH 中。

**3. 验证**

在源码目录验证，输出用户名即表示非交互认证成功：

```bash
/usr/bin/ssh -F ./ssh_config -o BatchMode=yes -o StrictHostKeyChecking=yes \
  -p 2222 deploy@192.0.2.10 'id -un'
```

若私钥有口令，先在运行 MCP 的环境中启动或连接 `ssh-agent`，再执行 `ssh-add ~/.ssh/id_ed25519`，确保 MCP 和连接池能访问该 agent。若使用自定义密钥文件名，请在 `~/.ssh/config` 中为目标配置对应的 `IdentityFile`。目标仍需在 MCP 中配置或临时授权。
