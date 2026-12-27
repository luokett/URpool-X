# URpool-X

![URpool-X 横幅](assets/banner.png)

[![Python](https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![URnetwork](https://img.shields.io/badge/URnetwork-ur.io-00A86B)](https://ur.io)
![Platform](https://img.shields.io/badge/Platform-Linux%20%7C%20macOS%20%7C%20Windows-555)

> 面向 URnetwork 的双账号家宽卡池、自动补池轮替与固定 Clash 订阅控制台。

## 简介

URpool-X 把「抽卡」和「使用」拆成两个账号：抽卡号只负责发现地点、创建代理、测速入库；主号只负责承载实际流量。卡池按网速和延迟综合排名，当前节点连续掉线时自动轮替到下一张卡，抽卡过程不会打断主号上网。

订阅只保留当前使用中/最优的一个节点与一个 `代理` 组，地址固定不变，客户端复制一次即可长期自动更新。控制台同时提供自用订阅、朋友分享、节点挑选、手动核验、服务器健康检查与系统设置。

项目只依赖 Python 标准库和系统 `curl`，不需要数据库服务、Node 构建或容器环境；数据目录、监听地址、端口和公网地址全部通过 `URNODE_*` 环境变量控制。

## 功能特性

### 双账号卡池

- **抽卡号 / 主号分离**：抽卡号只抽卡补池，主号只使用节点；抽卡不会顶掉主号当前连接。
- **卡池容量 10 张**：入池门槛为实测下载速度 ≥ 7 Mbps，并校验 HTTP 状态与下载完整性，失败样本不会污染排名。
- **provider 锁定**：创建代理时把 provider `client_id` 写入 `connect_location_id` 并持久化，切换时优先锁定同一 provider，避免只锁城市却换到另一户。
- **综合排名**：按「网速为主、延迟为辅」排序；当前节点连续 3 次巡检失败时自动轮替到排名最高的待选卡。
- **自动补池**：池内少于 7 张时由抽卡号自动补池，满 10 张停止；7 天过期清理，按 IP / provider / location 去重。
- **限流退避**：遇到上游创建限流时自动等待重试，不删除已有卡片；切换失败会尝试恢复原节点，卡片保留为待选。
- **串行保护**：抽卡、激活、自动轮替、手动重抽共用账号锁与状态标记，避免并发操作互相覆盖。

### 固定订阅

- **自用固定链接**：`/s/<sub_token>/sub.yaml`，节点变化不影响地址；控制台「订阅」页直接展示、复制、二维码和下载。
- **朋友分享链接**：`/f/<friend_token>/sub.yaml`，只包含一个当前最优的可分享节点与一个 `代理` 组；支持重置令牌与撤销。
- **朋友账号订阅**：每个朋友账号有独立固定链接 `/f/<friend_sub_token>/sub.yaml`，从授权节点中自动选择当前最优的一个，支持屏蔽 UDP、重置令牌。
- **规则开箱即用**：订阅只保留一个节点和一个 `代理` 组；除 DIRECT 规则外，AI 域名、自定义规则与默认流量全部指向 `代理`；内置控制台/监控域名直连、国内域名与进程直连、UDP 443/3478/19302 屏蔽、`GEOSITE,cn` 与 `GEOIP,CN` 直连。
- **订阅容错**：订阅生成异常时返回带 `Content-Length` 的 503，不会出现空响应或 EOF。
- **请求头鉴权**：可选 `headerAuth`，代理域名使用 `Proxy-Authorization: Bearer <token>`，不在订阅中暴露子域名令牌。

### 控制台

- **管理端四页**：总览 / 卡池 / 订阅 / 系统。
- **朋友端两页**：节点挑选 / 我的订阅与教程。
- **总览**：当前节点、KPI、地区筛选、搜索、排序、卡片/表格视图、测速、钉住、重抽、详情、浏览器核验、批量修复。
- **卡池**：抽卡进度、像素翻牌动效、卡池卡片、速度/延迟/纯净度/provider 标签、启用节点、暂停抽卡、日志。
- **订阅**：自用固定链接、朋友分享、朋友账号、自定义分流规则、`headerAuth` 与 UDP 屏蔽开关。
- **系统**：自动重抽、管理员改密、重置本人订阅、Komari 监控、服务器清单、SSL 证书与主机状态。
- **像素赛博 UI**：像素描边、霓虹配色、扫描线、抽卡像素翻牌；不使用闪烁或 glitch 文字动效，移动端底部导航适配。

### 安全与运维

- **独立会话**：`scrypt` 口令哈希、HMAC 签名会话 Cookie、30 天有效期、按 IP 登录限流、改密后旧会话失效。
- **令牌隔离**：`web_token`、`sub_token`、`friend_token` 分文件保存，权限 `0600`；订阅令牌与朋友令牌互不通用。
- **Origin 校验**：POST 请求校验 `Origin`、`Host`、`Sec-Fetch-Site` 与 `Content-Type`，降低跨站请求风险。
- **密钥不落库**：API Key 只保存在数据目录 `keys.json` 与内存；数据库不保存 API Key、登录口令或代理鉴权令牌。
- **健康检查**：节点巡检、SSL 证书到期、Komari 面板、服务器健康 URL 与主机磁盘/内存/负载信息。
- **部署兼容**：`deploy.sh` 可安装到 `/opt/urnode` 并注册 `urnode.service`；也支持直接 `python3 app.py` 运行。

## 架构

```mermaid
flowchart LR
    subgraph Client["客户端"]
        B["浏览器控制台"]
        C["Clash / FlClash / Clash Verge Rev"]
    end

    subgraph App["URpool-X 单进程服务"]
        H["HTTP 路由与会话鉴权"]
        S["状态与订阅生成"]
        P["卡池 / 重抽 / 轮替"]
        W["后台巡检与补池线程"]
        DB[("SQLite<br/>urnode.db")]
        K["keys.json / 令牌文件"]
    end

    subgraph Upstream["上游"]
        U1["抽卡账号"]
        U2["主号"]
        R["URnetwork API"]
    end

    B -->|"Cookie 会话"| H
    C -->|"固定订阅链接"| H
    H --> S
    H --> P
    S --> DB
    P --> DB
    W --> DB
    W --> P
    P -->|"创建 / 删除代理"| R
    W -->|"巡检 / 测速"| R
    U1 -->|"抽卡"| R
    U2 -->|"实际流量"| R
    P --> K
    S --> K
```

### 组件说明

| 组件 | 说明 |
| --- | --- |
| `app.py` | 单文件后端：配置、SQLite、账号与卡池、巡检、重抽、订阅生成、鉴权、朋友门户、HTTP 服务。 |
| `index.html` | 单文件前端：像素赛博控制台、管理端四页、朋友端两页、移动端适配；无外部 CDN 依赖。 |
| `qrcode.js` | 本地二维码生成库，用于订阅链接二维码展示。 |
| `deploy.sh` | 可选 systemd 部署脚本：安装到 `/opt/urnode`，写入 `urnode.service`，校验环境变量并等待就绪。 |
| `test_urnode_local.py` | 离线回归测试：路由、订阅、权限、探测、重抽、卡池、前端渲染等。 |
| `test_urpool_fixes.py` | 卡池与订阅修复回归测试：provider 锁定、激活失败恢复、测速校验、前端反馈等。 |
| `docs/` | 界面截图占位资源。 |

### 数据流

1. 后台巡检线程按 `PROBE_INTERVAL`（默认 180 秒）刷新代理列表并探测出口 IP、纯净度、延迟与速度。
2. 探测结果写入 `probes` 表；同一 `client_id` 的近期样本用于计算可用率、同 IP 率、热延迟 P50/P95、冷延迟与 AI 评分。
3. 抽卡号通过候选发现、provider 预检、创建代理、测速入库，把合格卡片写入 `pool` 表。
4. 主号当前节点连续失败时，`pool_auto_rotate` 选择排名最高的待选卡，经 `pool_activate` 切换；失败则恢复原节点。
5. 订阅生成时读取当前代理、近期样本、卡池与设置，输出 Clash YAML；节点增删不改变订阅 URL。

### 数据目录

`URNODE_HOME` 下主要文件：

| 文件 | 用途 | 权限建议 |
| --- | --- | --- |
| `urnode.db` | SQLite 数据库：探测样本、卡池、朋友、会话、设置、日志 | 仅服务用户可读 |
| `keys.json` | 各账号 API Key | `0600` |
| `relay.json` | 前置中转节点配置 | `0600` |
| `web_token` | 初始管理员口令 / 会话签名密钥 | `0600` |
| `sub_token` | 自用订阅令牌 | `0600` |
| `friend_token` | 朋友分享令牌 | `0600` |

> 数据目录包含账号凭据与订阅令牌，请勿提交到版本库、截图或公开日志。

## 快速开始

### 环境要求

- Python 3.9 或更高版本（需要 `hashlib.scrypt`）。
- 系统 `curl`（用于出口探测、延迟与测速）。
- 可选：`openssl`（读取本机证书到期时间）、`systemd`（使用 `deploy.sh` 时）。
- 可访问 URnetwork API 的网络环境。
- 一个未被占用的本地端口。

项目不需要 `pip install`，后端只使用 Python 标准库。

### 1. 获取代码

```bash
git clone <仓库地址> URpool-X
cd URpool-X
```

### 2. 直接启动

```bash
export URNODE_HOME="$HOME/.urpool-x"
export URNODE_BIND="127.0.0.1"
export URNODE_PORT="18300"
export URNODE_PUBLIC="http://127.0.0.1:18300"

python3 app.py
```

首次启动会在 `URNODE_HOME` 创建数据目录、数据库和令牌文件。初始管理员口令位于：

```bash
cat "$URNODE_HOME/web_token"
```

打开控制台：

```text
http://127.0.0.1:18300/
```

登录时用户名填 `admin` 或留空，口令填 `web_token` 内容。登录后建议立即在「系统」页修改管理员口令。

### 3. 接入账号

在控制台「总览」点击「接入新号」，建议接入两个 URnetwork 账号：

| 用途 | 建议别名 | 说明 |
| --- | --- | --- |
| 主号 | `google` | 实际使用节点，进入自用订阅 |
| 抽卡号 | `pool` | 只抽卡补池，不进入订阅 |

支持两种接入方式：

- **API Key**：以 `urn_` 开头，直接保存并校验代理列表。
- **Auth Code**：一次性授权码，服务端换取登录凭据后创建长期 API Key。

API Key 在 ur.io 账号页创建并妥善保存；不要写入仓库、截图或公开日志。

### 4. 验证订阅

登录后进入「订阅」页，复制「我的订阅（自用）」中的固定链接，或直接访问：

```text
http://127.0.0.1:18300/s/<sub_token>/sub.yaml
```

返回内容应为合法 Clash YAML。首次接入账号后，后台会自动巡检并尝试创建代理；卡池页可查看抽卡进度与卡片。

### 5. 使用 deploy.sh 部署（可选）

在支持 systemd 的 Linux 上：

```bash
sudo URNODE_HOME=/opt/urnode \
     URNODE_BIND=127.0.0.1 \
     URNODE_PORT=18300 \
     URNODE_PUBLIC=https://panel.example.com \
     bash deploy.sh
```

脚本会：

- 校验 `URNODE_PORT`、`URNODE_BIND`、`URNODE_PUBLIC` 等环境变量；
- 安装 `app.py`、`index.html`、`qrcode.js` 到 `/opt/urnode`；
- 写入 `/etc/systemd/system/urnode.service` 并启动；
- 等待 `/api/auth/me` 就绪后输出控制台地址与初始口令读取命令。

### Windows PowerShell 示例

```powershell
$env:URNODE_HOME="$HOME\.urpool-x"
$env:URNODE_BIND="127.0.0.1"
$env:URNODE_PORT="18300"
$env:URNODE_PUBLIC="http://127.0.0.1:18300"
python app.py
```

## 配置

### 环境变量

| 变量 | 默认值 | 说明 |
| --- | --- | --- |
| `URNODE_HOME` | `/opt/urnode` | 数据目录，保存数据库、`keys.json`、令牌与中转配置。 |
| `URNODE_BIND` | `127.0.0.1` | 监听地址。仅本机访问填 `127.0.0.1`；局域网/公网访问填 `0.0.0.0`。 |
| `URNODE_PORT` | `18300` | 控制台与订阅监听端口，范围 1–65535。 |
| `URNODE_PUBLIC` | `http://127.0.0.1:<PORT>` | 对外访问地址，用于生成订阅链接与 Cookie 安全判断。必须是完整 `http(s)://` 地址，路径只支持 `/` 或 `/urnode/`。 |
| `URNODE_CERT_DOMAIN` | `URNODE_PUBLIC` 主机名 | 证书到期检查域名；本机/回环地址会跳过。 |
| `URNODE_REF_NAME` | `Washington, D.C.` | 美东目标点显示名称。 |
| `URNODE_REF_LAT` | `38.9072` | 美东目标点纬度，范围 -90–90。 |
| `URNODE_REF_LON` | `-77.0369` | 美东目标点经度，范围 -180–180。 |
| `URNODE_REF_TZ` | `America/New_York` | 美东目标点时区，用于严格美东判定。 |
| `URNODE_KOMARI_URL` | 空 | 可选 Komari 监控面板地址，也可在控制台「系统」页填写。 |

### 反向代理与子路径

- 根路径部署：`URNODE_PUBLIC=https://panel.example.com`，控制台为 `https://panel.example.com/`。
- 子路径部署：`URNODE_PUBLIC=https://panel.example.com/urnode`，控制台为 `https://panel.example.com/urnode/`，订阅链接自动带 `/urnode` 前缀。
- 反向代理需转发 `Host`、`X-Forwarded-Proto`、`X-Real-IP`，并保留 `Cookie`。
- 建议在反向代理层启用 HTTPS；`URNODE_PUBLIC` 为 `https://` 时，会话 Cookie 自动带 `Secure`。
- 控制台域名已自动写入订阅直连规则，无需手动添加。

### 运行参数（代码内常量）

以下参数在 `app.py` 顶部定义，按需修改后重启生效：

| 常量 | 默认 | 说明 |
| --- | --- | --- |
| `POOL_TARGET` | `10` | 卡池目标容量。 |
| `POOL_MIN_SPEED` | `7` | 入池最低下载速度（Mbps）。 |
| `POOL_REFILL_THRESHOLD` | `7` | 低于该数量自动补池。 |
| `FRAUD_MAX` | `15` | 通用纯净度上限。 |
| `EAST_FRAUD_MAX` | `8` | 美东严格纯净度上限。 |
| `EAST_MAX_KM` | `350` | 美东目标点最大距离。 |
| `DOWN_STREAK` | `3` | 连续失败多少次判定掉线。 |
| `PROBE_INTERVAL` | `180` | 后台巡检间隔（秒）。 |
| `REDRAW_MAX` | `8` | 单轮重抽最多尝试次数。 |

## 订阅

### 固定链接

| 类型 | 路径 | 说明 |
| --- | --- | --- |
| 自用订阅 | `/s/<sub_token>/sub.yaml` | 管理员本人使用，只包含当前使用中/最优的一个节点与一个 `代理` 组；固定不变。 |
| 朋友分享 | `/f/<friend_token>/sub.yaml` | 管理员快速分享，只包含一个当前最优的可分享节点与一个 `代理` 组；固定不变。 |
| 朋友账号订阅 | `/f/<friend_sub_token>/sub.yaml` | 每个朋友账号独立链接，从授权范围与节点选择中自动取当前最优的一个节点。 |

- 订阅链接固定不变，节点增删、重抽、卡池轮替都不会改变 URL；客户端复制一次即可长期自动更新。
- 订阅配置包含 `profile-update-interval: 1`，客户端每小时自动更新。
- 在链接后加 `?download=1` 会以附件形式下载 YAML。
- 只有点击「重置本人订阅」「重置分享令牌」或重置朋友账号令牌时，对应链接才会变化；旧链接立即失效。
- 订阅链接包含访问令牌，请勿公开分享；泄露后请立即重置。

### 订阅规则

生成的 Clash 配置包含：

- `GEOSITE,private,DIRECT` 与国内进程/域名直连；
- 控制台、证书域名、Komari 监控域名自动 `DIRECT`，复制链接即可使用，无需手动加直连规则；
- 可选 UDP 443 / 3478 / 19302 屏蔽（`block_udp`）；
- 只保留一个节点与一个 `代理` 组（`select`）；
- 常见 AI 域名、自定义非 DIRECT 规则与默认流量全部指向 `代理`；
- `GEOSITE,cn,DIRECT`、`GEOIP,CN,DIRECT,no-resolve`；
- 自用与朋友订阅均使用 `MATCH,代理`；
- `fake-ip` DNS、禁用 IPv6、`unified-delay`、`tcp-concurrent`、连接保活参数；
- 不再生成 AI / 美东 / AI自动选 / 家宽自动 / 前置中转等额外组与节点；前置中转配置仅保留兼容，不进入单节点订阅。

### 使用步骤

1. 登录控制台，进入「订阅」页。
2. 在「我的订阅（自用）」复制固定链接，或点击「下载 YAML」/「二维码」。
3. 在 FlClash：配置 → 订阅 → 新建 → 粘贴链接 → 更新。
4. 在 Clash Verge Rev：订阅 → 新建 → 粘贴链接 → 导入 → 选择节点。
5. 之后节点变化由客户端自动更新，无需重复复制链接。

### 朋友分享与朋友账号

- **朋友分享**：在「订阅」页勾选可分享账号，点击「生成 / 更新分享链接」；订阅会从可分享账号中自动选择当前最优的一个节点；美东、锁定、抽卡账号不会进入分享。
- **朋友账号**：在「订阅」页「朋友账号」中新建，设置用户名、口令、授权范围、是否启用、默认 UDP 屏蔽。
- **朋友端**：朋友登录后可挑选节点、保存选择、切换 UDP 屏蔽、重置自己的订阅令牌、查看 FlClash / Clash Verge Rev 教程。
- **权限隔离**：朋友只能访问 `/api/portal/*`，不能访问管理端 API；朋友账号停用、删除或改密后旧会话失效。

### 常见订阅状态

| 状态 | 含义 | 处理 |
| --- | --- | --- |
| `200` | 返回 Clash YAML | 正常。 |
| `404` | 令牌不存在、已撤销或朋友已停用 | 检查链接是否被重置/撤销。 |
| `503` | 暂无可用节点或订阅生成异常 | 检查账号代理、卡池与日志；响应带 `Content-Length`，不会 EOF。 |

## 控制台

### 管理端

| 页面 | 主要能力 |
| --- | --- |
| 总览 | 当前节点、KPI、筛选/搜索/排序、卡片/表格、测速、钉住、重抽、详情、浏览器核验、批量修复、接入新号。 |
| 卡池 | 抽卡进度、像素翻牌动效、卡片列表、速度/延迟/纯净度/provider 标签、启用节点、暂停抽卡、日志。 |
| 订阅 | 自用固定订阅、朋友分享、朋友账号、自定义分流规则、`headerAuth`、UDP 屏蔽。 |
| 系统 | 自动重抽、管理员改密、重置本人订阅、Komari、服务器清单、SSL 证书、主机状态。 |

### 朋友端

| 页面 | 主要能力 |
| --- | --- |
| 节点挑选 | 勾选授权节点、保存选择、UDP 屏蔽、重置订阅令牌、下载 YAML。 |
| 我的订阅与教程 | 固定订阅链接、复制/下载、FlClash 与 Clash Verge Rev 教程、规则提示。 |

### 卡池与验证

- 卡池卡片显示排名、地点、速度、延迟、纯净度、IP、provider 锁定与住宅标签。
- 浏览器核验用于手动确认出口 IP 的 IPPure 分数、住宅/广播属性；核验只对当前 IP 生效，换 IP 后自动失效。
- 支持钉住节点（不自动重抽/轮替）与永久锁定节点（`LOCKED`，禁止替换/删除/分享）。
- 前置中转配置与 API 仍保留兼容，但单节点订阅不再展开中转节点或 `前置中转` 组。

## 截图（占位）

> 以下为界面截图占位，替换 `docs/` 下对应图片即可更新；截图内容不包含真实域名、邮箱或密钥。

| 总览 | 卡池 |
| --- | --- |
| ![总览](docs/console.png) | ![卡池](docs/redraw.png) |

| 订阅 | 表格视图 |
| --- | --- |
| ![订阅](docs/subscription.png) | ![表格](docs/table.png) |

| 节点详情 | 重抽日志 |
| --- | --- |
| ![节点详情](docs/node-detail.png) | ![重抽日志](docs/redraw-log.png) |

| 终端启动 |
| --- |
| ![终端](docs/terminal.png) |

## 测试

项目自带离线回归测试，不访问真实上游、不写入真实数据目录：

```bash
python3 -m py_compile app.py test_urpool_fixes.py
python3 -B test_urnode_local.py
python3 -B test_urpool_fixes.py
```

覆盖范围包括：

- 旧数据库迁移、路由与子路径挂载、Cookie 与会话、登录限流、Origin 校验；
- 账号接入、代理刷新、探测缓存、测速校验、浏览器核验、订阅生成与 503 容错；
- 卡池 provider 锁定、抽卡入库、激活失败恢复、自动轮替、自动补池；
- 朋友账号 CRUD、权限隔离、订阅令牌轮换、朋友端节点挑选；
- 前端函数契约、XSS 转义、脚本语法、卡池按钮状态反馈。

## FAQ

**初始管理员口令在哪里？**

在 `URNODE_HOME/web_token`。首次登录用户名填 `admin` 或留空，口令填该文件内容；登录后请在「系统」页修改口令。

**为什么建议两个账号？**

抽卡号只负责发现和创建代理，主号只负责实际流量。两者分离后，抽卡不会打断主号，配额和风控影响也更清晰。

**订阅链接会变化吗？**

不会。自用订阅、朋友分享、朋友账号订阅都是固定链接；只有主动重置令牌或撤销分享时才会变化。节点增删、重抽、卡池轮替不会改变 URL。

**复制订阅链接后需要手动加规则吗？**

不需要。订阅已内置控制台/监控域名直连、国内直连与 UDP 屏蔽；除 DIRECT 外所有规则统一指向 `代理` 组，复制链接导入客户端即可使用。

**为什么卡池没有新卡片？**

检查抽卡号是否已接入且未被钉住/锁定；查看卡池页进度与日志；确认上游供应、限流状态与入池门槛（≥ 7 Mbps、住宅、非广播、纯净度 ≤ 15）。

**为什么切换节点失败？**

切换会先尝试锁定 provider 创建新代理并实测；失败或限流时会尝试恢复原节点，卡片保留为待选。可查看卡池进度与日志，稍后重试。

**朋友为什么看不到美东节点？**

美东与锁定节点仅限本人使用，不会进入朋友分享或朋友账号订阅；这是权限设计，不是故障。

**`headerAuth` 是什么？**

开启后代理节点使用 `proxy_host` 与 `Proxy-Authorization: Bearer <token>` 请求头，不在订阅中暴露带令牌的子域名；关闭时使用子域名令牌。可在「订阅」页切换。

**为什么订阅返回 503？**

常见原因：暂无可用节点、账号没有托管代理、朋友账号被停用/撤销，或订阅生成异常。503 响应带 `Content-Length`，不会出现空响应或 EOF；请查看服务日志与账号状态。

**公网无法访问控制台或订阅怎么办？**

依次检查：

1. `URNODE_BIND` 是否为 `0.0.0.0`（或反向代理可访问的地址）。
2. 防火墙/安全组是否放行 `URNODE_PORT`。
3. `URNODE_PUBLIC` 是否为客户端可访问的完整 `http(s)://` 地址。
4. 反向代理是否正确转发 `Host`、`X-Forwarded-Proto`、`X-Real-IP` 与 `Cookie`。
5. 子路径部署时 `URNODE_PUBLIC` 是否带 `/urnode`。

**端口被占用怎么办？**

修改 `URNODE_PORT` 为其他未占用端口并重启；同时更新 `URNODE_PUBLIC` 与客户端订阅地址中的端口。

**API Key 泄露怎么办？**

立即在 ur.io 撤销对应 API Key 并重新创建，更新本机 `keys.json` 或通过控制台重新接入账号，然后重启服务；同时检查订阅链接是否外泄并重置令牌。

**支持 Docker 吗？**

项目不依赖容器，直接 `python3 app.py` 即可运行；如需容器化，可自行使用 Python 3.9+ 镜像封装，并挂载 `URNODE_HOME` 数据目录。

**支持哪些平台？**

支持能运行 Python 3.9+ 与 `curl` 的 Linux、macOS、Windows。`deploy.sh` 仅适用于使用 systemd 的 Linux。

**日志在哪里？**

默认输出到启动终端；使用 systemd 时可通过 `journalctl -u urnode.service` 查看。日志不会打印 API Key 或订阅令牌。

## 安全与隐私

- 不要在仓库、截图、Issue 或公开日志中放置真实域名、邮箱、API Key、订阅链接或数据目录内容。
- `URNODE_HOME` 建议使用独立目录并限制权限；`keys.json`、`relay.json`、`web_token`、`sub_token`、`friend_token` 应为 `0600`。
- 公网部署建议启用 HTTPS 反向代理，并限制控制台访问范围；订阅链接本身即访问凭证。
- 管理员改密后旧管理员会话失效；朋友账号停用、删除或改密后旧朋友会话失效。
- 订阅生成异常时不会返回半截 YAML；错误响应只包含通用提示，不泄露凭据。

## 许可

本项目采用 MIT License。你可以自由使用、修改和分发，但需保留版权声明与许可声明。完整条款见仓库中的 `LICENSE` 文件。
