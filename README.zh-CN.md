# SSH Pool MCP

让 AI Agent 通过 SSH 在远程主机执行命令，按项目和会话复用连接。支持 Codex、Claude Code、Cursor、Gemini CLI、Copilot CLI、OpenCode 和 Antigravity。

## 使用场景

- **管理小内存服务器**。Agent 在本机运行，通过 SSH 查看日志、执行测试或部署命令，减少服务器运行 Agent 所需的内存开销。
- **减少服务器上的 Agent 凭据暴露面**。Agent 和本地配置留在本机，命令通过指定 SSH 账号执行。应为账号配置适当权限并审查执行的命令。
- **隔离环境工作流**。在 Docker 或虚拟机中运行 Claude Code，再通过 SSH 操作工作主机。当前服务端以 macOS 为运行环境，尚未提供 Linux 容器内安装或容器到 macOS MCP 的桥接方案。使用此场景需要自行解决客户端到服务端的通道、网络与 SSH 凭据配置。

## 工作方式

```text
本机 Agent → ssh_pool MCP → 本机连接池 → SSH → 目标主机
```

安装时无需填写目标 IP，MCP 客户端按配置启动服务。聊天中可以临时授权目标，也可以保存项目目标或跨项目共享目标。

## 前置条件

- macOS、Bash、Python 3.11+（含 venv 和 pip）以及 `/usr/bin/ssh`。首次安装需要下载 Python 依赖。
- MCP 运行环境允许创建子进程和 Unix 套接字，并能访问目标主机。远端需要 SSH 和 POSIX `sh`。
- 使用密钥或 ssh-agent 登录，通过可信渠道核对主机指纹。

## 快速开始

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

让 Agent 协助安装时，可使用 [Agent 安装提示词](AGENT_INSTALL.md)。

## 安装选项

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

### 在聊天中保存

```text
把 192.0.2.10 保存到当前项目，用户名 deploy，端口 2222，远程目录 /srv/app。
先不要连接。
```

Agent 使用 `save_target` 发起确认，确认后写入 `.ssh-pool/targets.toml`。默认用户 `root`、端口 `22`、远程目录 `~/`。也可以要求保存刚刚使用的临时目标。

需要跨项目共享时，请明确要求保存到当前用户的共享目标。共享清单位于 `~/.ssh-pool/shared.toml`，查询和执行时须显式指定 `scope="global"`。默认只使用项目清单，不自动回退。安装范围与目标保存范围分别决定。

### 通过命令配置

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

需要同时创建项目清单、客户端注册和 Agent 项目指引时，可使用初始化向导。

```bash
.venv/bin/python init_project.py

.venv/bin/python init_project.py "/path/to/project" \
  --ip 192.0.2.10 --user deploy --port 2222 --cwd '/srv/app' --agents codex,claude
```

向导默认目录为 `./targets/<ip>`，必要时会创建目录。初始化使用 `--project`，只允许项目清单。普通局部安装使用 `--workspace`，没有清单时支持临时引导。

## 首次连接和使用

通过可信渠道核对主机指纹后，在源码目录验证 SSH 登录。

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
| `save_target` | 确认后保存项目或共享目标 |
| `open_session` | 创建独立会话 |
| `ssh_exec` | 在指定主机执行命令 |
| `session_status`、`close_session` | 查看状态或释放会话连接 |

每条命令使用独立远程 shell。需要共享变量的步骤放在同一条命令中，本地文件工具仍操作本地文件。检查执行结果的 `status`、`exit_code` 和截断标记。超时或断线时远端状态可能未知，核实后再决定是否重试。

## 连接池和安全

默认每 IP 最多 4 条 SSH 主连接，空闲 600 秒后回收，全局最多 32 条。可在 `pool.toml` 调整，修改后需等待旧连接池退出或重启后生效。

SSH 账号权限决定远端可执行的操作，`cwd` 不限制可访问路径。只在可信项目中使用，核对目标和命令，避免提交敏感配置。临时授权期间，项目根目录、`.ssh-pool` 或 `.codex` 目录变化可能触发重新授权。

## 测试

```bash
python3 -m unittest discover -s tests -v

# 可选的本机 SSH 回环测试
python3 -m pip install asyncssh==2.24.2
python3 tests/loopback.py
```

回环测试使用临时密钥和本机 OpenSSH，实际主机的网络与认证仍需单独验证。

## 配置 SSH 公钥认证

以下示例将 `192.0.2.10`、`deploy` 和 `2222` 替换成目标 IP、用户和端口。

**1. 生成密钥并加载到 ssh-agent**

```bash
mkdir -p ~/.ssh && chmod 700 ~/.ssh
ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519_ssh_pool
ssh-add ~/.ssh/id_ed25519_ssh_pool
```

建议设置私钥口令。若密钥文件已存在，请选择其他名称，避免覆盖。私钥留在本机，勿提交或发送给他人。

**2. 安装公钥**

先从可信渠道获取服务器主机指纹，首次连接时核对并接受。然后使用已有登录方式追加公钥，可能需要输入服务器密码。

```bash
ssh -o StrictHostKeyChecking=ask -p 2222 deploy@192.0.2.10 'id -un'
cat ~/.ssh/id_ed25519_ssh_pool.pub | ssh -o StrictHostKeyChecking=yes -p 2222 deploy@192.0.2.10 \
  'umask 077; mkdir -p ~/.ssh && chmod 700 ~/.ssh && cat >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys'
```

如果无法登录，请管理员将 `.pub` 公钥内容加入目标账号的 `~/.ssh/authorized_keys`。

**3. 配置并验证**

将以下内容加入本机 `~/.ssh/config`，`Host` 填写 MCP 目标 IP。

```sshconfig
Host 192.0.2.10
    IdentityFile ~/.ssh/id_ed25519_ssh_pool
```

在源码目录验证，输出用户名即表示无交互认证成功。

```bash
/usr/bin/ssh -F ./ssh_config -o BatchMode=yes -o StrictHostKeyChecking=yes \
  -p 2222 deploy@192.0.2.10 'id -un'
```

若 `ssh-add` 无法连接代理，请先启动或启用 `ssh-agent`。确保 MCP 客户端和连接池能访问加载了密钥的代理。目标仍需在 MCP 中配置或临时授权。
