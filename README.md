# URpool-X

![URpool-X 横幅](assets/banner.webp)

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![URnetwork](https://img.shields.io/badge/URnetwork-ur.io-00A86B)](https://ur.io)
![Platform](https://img.shields.io/badge/Platform-Linux%20%7C%20macOS%20%7C%20Windows-555)
![PRs Welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)

> 面向 URnetwork 的多账号节点池管理与 Clash 固定订阅工具。

## 简介

URpool-X 将多个 URnetwork 账号的节点能力聚合到一个本地服务中：使用抽卡账号完成节点发现与抽取，使用账号承载实际代理流量，并将可用节点统一暴露为本地代理端口和固定不变的 Clash 订阅地址。

项目通过环境变量控制数据目录、监听地址、端口和公网访问地址，适合在个人电脑、家庭服务器或小型 VPS 上运行。

## 功能

- **多账号池管理**：支持同时接入多个 URnetwork 账号，按用途区分抽卡账号与使用账号。
- **节点抽取与池化**：自动发现、抽取并维护可用节点，节点变化不会影响客户端订阅地址。
- **健康检查**：对节点池中的节点进行可用性检查，降低失效节点对代理体验的影响。
- **固定 Clash 订阅**：订阅路径固定为 `/clash`，节点增删后客户端无需更换 URL。
- **本地与公网监听**：通过 `URNODE_BIND` 控制仅本机监听或对外监听，通过 `URNODE_PUBLIC` 生成客户端可访问的订阅地址。
- **环境变量配置**：使用 `URNODE_HOME`、`URNODE_BIND`、`URNODE_PORT`、`URNODE_PUBLIC` 完成主要配置，便于脚本化和进程管理。
- **轻量运行**：直接使用 `python3 app.py` 启动，无需额外容器环境。
- **双账号策略**：抽卡账号专门获取节点，使用账号专门跑流量，减少配额与风控互相影响。

## 架构

```mermaid
flowchart LR
    U1["抽卡账号<br/>ur.io"] -->|"API Key"| C["app.py 控制面"]
    U2["使用账号<br/>ur.io"] -->|"运行节点 / 出口流量"| P["代理出口"]
    C --> D["节点发现与抽卡"]
    D --> N["节点池"]
    N --> H["健康检查"]
    H --> L["本地代理监听<br/>URNODE_BIND:URNODE_PORT"]
    L --> S["固定订阅<br/>/clash"]
    S --> K["Clash 客户端"]
    L --> P
    E["环境变量<br/>URNODE_HOME / BIND / PORT / PUBLIC"] --> C
```

组件说明：

- **`app.py` 控制面**：读取环境变量，管理账号、节点池、代理监听和订阅生成。
- **抽卡账号**：通过 API Key 与 ur.io 交互，负责节点发现和抽取。
- **使用账号**：承载实际代理流量，是节点池的出口来源。
- **节点池与健康检查**：汇总可用节点并持续检查，供代理监听和 Clash 订阅使用。
- **固定订阅 `/clash`**：Clash 客户端只依赖固定 URL，不依赖具体节点数量或名称。
- **`URNODE_HOME` 数据目录**：保存运行状态和账号配置，建议与代码目录分离并妥善保护。

## 前置准备

### 1. 注册 URnetwork 账号

1. 打开 [ur.io](https://ur.io)。
2. 注册 URnetwork 账号，并按提示完成邮箱验证。
3. 免费版提供 **30 GiB/天** 流量额度，**无需信用卡**。
4. 建议注册 **两个账号**：
   - **抽卡账号**：专门用于节点发现与抽取，不承载实际代理流量。
   - **使用账号**：专门承载实际代理流量。
5. 两个账号分别完成邮箱验证，并分别获取 API Key。

### 2. 获取 API Key

1. 登录 ur.io 控制台。
2. 进入账户设置或开发者 / API 区域，找到 API Keys 页面。
3. 创建新的 API Key，按用途命名，例如 `urpool-draw` 和 `urpool-use`。
4. 复制并安全保存 API Key；部分界面只显示一次。
5. 抽卡账号和使用账号分别创建并保存各自的 API Key。
6. 启动 URpool-X 时按提示粘贴 API Key。不要将 API Key 提交到仓库、截图或公开日志。

> 不同时期 ur.io 控制台菜单名称可能调整，请以站点实际界面为准。

### 3. 本机环境

- Python 3.10 或更高版本。
- 可访问 ur.io 的网络环境。
- 一个未被占用的本地端口。
- 如需公网订阅，准备可被 Clash 客户端访问的 IP 或域名，并完成端口转发或反向代理。

## 快速开始

先克隆仓库并进入项目目录，然后执行：

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

export URNODE_HOME="$HOME/.urpool-x"
export URNODE_BIND="127.0.0.1"
export URNODE_PORT="7890"
export URNODE_PUBLIC=""

python3 app.py
```

首次启动时按提示录入抽卡账号和使用账号的 API Key。看到监听日志后，可访问：

```text
http://127.0.0.1:7890/clash
```

确认订阅可以正常返回。

Windows PowerShell 示例：

```powershell
$env:URNODE_HOME="$HOME\.urpool-x"
$env:URNODE_BIND="127.0.0.1"
$env:URNODE_PORT="7890"
$env:URNODE_PUBLIC=""
python app.py
```

## 配置

| 环境变量 | 说明 | 示例 / 默认 |
| --- | --- | --- |
| `URNODE_HOME` | 数据目录，用于保存运行状态和账号配置 | `$HOME/.urpool-x` |
| `URNODE_BIND` | 监听地址。仅本机访问填 `127.0.0.1`；需要局域网或公网访问填 `0.0.0.0` | `127.0.0.1` |
| `URNODE_PORT` | 代理与订阅服务监听端口 | `7890` |
| `URNODE_PUBLIC` | 客户端访问本服务时使用的主机名或 IP，可带端口；留空时使用 `URNODE_BIND` 与 `URNODE_PORT` | `node.example.com:7890` |

补充说明：

- API Key 在首次启动时按提示录入，并保存到 `URNODE_HOME` 指定的数据目录。
- 修改环境变量后需要重启 `python3 app.py` 才会生效。
- `URNODE_PUBLIC` 只填写主机名或 IP 及端口，不要填写 `http://` 或 `https://`。
- 不要将 `URNODE_HOME` 数据目录提交到版本库。
- 如需公网暴露，建议在反向代理层增加 TLS 和访问控制，避免订阅链接被无关人员获取。

## Clash 订阅固定链接

订阅路径固定为 `/clash`。只要监听端口、`URNODE_PUBLIC` 和路径不变，节点增删不会改变订阅地址。

本地访问：

```text
http://127.0.0.1:7890/clash
```

通过 `URNODE_BIND` 和 `URNODE_PORT` 访问：

```text
http://<URNODE_BIND>:<URNODE_PORT>/clash
```

通过 `URNODE_PUBLIC` 访问：

```text
http://<URNODE_PUBLIC>/clash
```

例如 `URNODE_PUBLIC` 设置为 `node.example.com:7890` 时，订阅地址为：

```text
http://node.example.com:7890/clash
```

将上述固定链接填入 Clash 客户端的订阅或配置 URL。若使用 HTTPS 反向代理，将 `http` 改为 `https`，并保留 `/clash` 路径。订阅链接可能包含访问凭证，请勿公开分享。

## FAQ

**免费版额度是多少？**

URnetwork 免费版为 **30 GiB/天**，无需信用卡。额度按账号计算，请合理使用，避免异常高频请求。

**为什么建议注册两个账号？**

抽卡账号只负责节点发现与抽取，使用账号只负责承载代理流量。两者分离后，配额消耗和风控影响更清晰，也便于单独更换或撤销某个账号的 API Key。

**订阅地址会变化吗？**

不会。只要 `URNODE_PORT`、`URNODE_PUBLIC` 和 `/clash` 路径不变，订阅地址就是固定的。节点数量或名称变化不会影响客户端配置。

**需要安装 Docker 吗？**

不需要。项目可直接使用 `python3 app.py` 运行。仓库未提供容器文件时，以 Python 方式启动即可。

**启动时提示端口被占用怎么办？**

修改 `URNODE_PORT` 为其他未占用端口，然后重启 `python3 app.py`。同时更新 Clash 客户端中的订阅地址端口。

**公网无法访问订阅地址怎么办？**

依次检查：

1. `URNODE_BIND` 是否设置为 `0.0.0.0`。
2. 防火墙或安全组是否放行 `URNODE_PORT`。
3. `URNODE_PUBLIC` 是否填写为客户端可访问的主机名或 IP。
4. 反向代理是否正确转发到本机监听端口。

**API Key 泄露了怎么办？**

立即登录 ur.io 撤销对应 API Key 并重新创建，然后更新本机配置并重启服务。同时检查订阅链接是否已经外泄。

**支持哪些平台？**

支持能够运行 Python 3.10+ 的 Linux、macOS 和 Windows。

**日志在哪里查看？**

默认输出到启动终端。使用 systemd、supervisor 或其他进程管理器时，可按对应方式收集标准输出和标准错误。

**如何反馈问题？**

请使用仓库的 Issues 功能提交问题描述、运行环境和相关日志。提交前请移除 API Key、订阅链接和其他敏感信息。

## MIT 许可

本项目采用 MIT License。你可以自由使用、修改和分发，但需保留版权声明与许可声明。完整条款见仓库中的 `LICENSE` 文件。