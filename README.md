# 横幅与徽章

```markdown
<div align="center">

<img src="assets/banner.webp" alt="URpool-X Banner" width="100%" />

# URpool-X

**URnetwork 住宅代理 · 卡池化管理 · 像素赛博控制台**

[![License: MIT](https://img.shields.io/badge/License-MIT-22d3ee.svg?style=flat-square&labelColor=0b0f14)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg?style=flat-square&labelColor=0b0f14&logo=python&logoColor=white)](pyproject.toml)
[![Docker](https://img.shields.io/badge/Docker-ready-2496ED.svg?style=flat-square&labelColor=0b0f14&logo=docker&logoColor=white)](docker-compose.yml)
[![Clash](https://img.shields.io/badge/Clash-Subscription-e1002a.svg?style=flat-square&labelColor=0b0f14)](docs/subscription.md)
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-a855f7.svg?style=flat-square&labelColor=0b0f14)](CONTRIBUTING.md)

</div>

---

URpool-X 是一款面向 URnetwork 住宅代理的**卡池管理器**：把“抽卡”与“使用”拆成两条完全独立的账号流水线，聚合成一个带健康度、可自动补池、能自动轮替的代理池，再通过一条**固定不变的 Clash 订阅链接**对外交付。

界面是一整块像素赛博控制台——霓虹网格、CRT 扫描线、实时卡池水位，让你在凌晨三点也能一眼看清哪条线路在掉队。

> 一次接入，长期有效；账号互不干扰，卡池自动续命。

---

## 目录

- [为什么是 URpool-X](#为什么是-urpool-x)
- [功能特性](#功能特性)
- [架构概览](#架构概览)
- [快速开始](#快速开始)
- [配置说明](#配置说明)
- [Clash 订阅](#clash-订阅)
- [抽卡与轮替机制](#抽卡与轮替机制)
- [限流退避](#限流退避)
- [FAQ](#faq)
- [贡献与许可](#贡献与许可)

---

## 为什么是 URpool-X

自己拼一个住宅代理卡池，通常会遇到四个典型问题：

| 痛点 | 表现 | URpool-X 的回答 |
| --- | --- | --- |
| 账号混用 | 抽卡账号和消费账号绑在一起，一轮限流会拖垮全部 | **双账号分离**：抽卡账号只负责抽卡，使用账号只负责兑换，互不交叉 |
| 卡池挨饿 | 代理用一条少一条，半夜池子归零 | **自动补池**：水位低于阈值自动触发抽卡补齐 |
| 代理老化 | 同一条线路挂很久，延迟与成功率持续下滑 | **自动轮替**：按存活时长与健康分淘汰换新 |
| 订阅链接乱跳 | 每次改动都要重新导入客户端 | **固定订阅链接**：`/sub/clash` 永远指向最新池内容 |

---

## 功能特性

- 🎮 **像素赛博 UI** — 复古网格 + 霓虹描边 + 扫描线，卡池、抽卡记录、限流状态实时可见。
- 🃏 **双账号抽卡/使用分离** — `source_accounts`（抽卡）与 `consumer`（使用）走两条独立通道，单个账号触顶不影响另一条。
- 🔁 **自动补池** — 卡池水位低于 `refill_threshold` 自动补齐到 `pool_size`。
- ⏳ **自动轮替** — 按 `rotate_interval` 与 `max_age` 分批换血，不再复用已经明显变差的线路。
- 🔗 **Clash 订阅固定链接** — 链接恒定，服务端把内容映射到最新池；客户端无需反复导入。
- 🚦 **限流退避** — 指数退避 + 抖动，支持 `Retry-After`，打穿阈值后自动让出窗口，不把账号抽干。
- 📈 **健康度评分** — 成功率、延迟、连续失败计数综合打分，低分线路优先下线。
- ⚡ **热重载** — 修改配置后无需重启进程，池策略即刻生效。
- 🧩 **零外部依赖运行** — 单二进制/单容器，SQLite 本地持久化，重启不丢池。

---

## 架构概览

```mermaid
flowchart TD
    subgraph Accounts["账号层"]
        A1[抽卡账号 A]
        A2[抽卡账号 B]
        U1[使用账号]
    end

    subgraph Core["核心调度"]
        D[Drawer 抽卡器]
        B[Binder 兑换/绑定器]
        P[(Card Pool 卡池 SQLite)]
        R[Rotator 轮替器]
        G[Health & RateLimit Guard]
    end

    subgraph Output["出口层"]
        E[Proxy Exporter]
        S[订阅服务 /sub/clash]
        W[像素赛博 Web 控制台]
    end

    A1 --> D
    A2 --> D
    D -->|写入新卡| P
    U1 --> B
    B -->|绑定生效| P
    P --> G
    G -->|低分淘汰| R
    R --> P
    P --> E
    E --> S
    S --> C[Clash / Mihomo 客户端]
    P --> W
    G --> W
```

**数据流一句话版**：抽卡账号产出卡 → 使用账号绑定激活 → 写入卡池 → 健康守卫挑出可用的 → 出口层聚合 → 订阅服务稳定吐出 Clash 配置。

---

## 快速开始

### 方式一：Docker Compose（推荐）

```bash
git clone https://github.com/<你的仓库>/URpool-X.git
cd URpool-X

cp conf/urpool.example.yaml conf/urpool.yaml

# 填入账号令牌（推荐使用环境变量方式）
export UR_DRAW_A="xxxxxxxx"
export UR_DRAW_B="yyyyyyyy"
export UR_USE="zzzzzzzz"

docker compose up -d
```

启动后打开控制台：

```
http://127.0.0.1:8080
```

订阅地址：

```
http://127.0.0.1:8080/sub/clash
```

### 方式二：本地运行

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e .

cp conf/urpool.example.yaml conf/urpool.yaml
urpool-x run --config conf/urpool.yaml
```

### 首次启动检查清单

- [ ] 控制台能打开，像素网格正常渲染
- [ ] 抽卡账号状态为 `OK`，无 429
- [ ] 卡池水位 > 0（低于阈值时会自动补池）
- [ ] `/sub/clash` 返回可导入的 YAML
- [ ] 客户端导入后节点数 > 0

---

## 配置说明

配置文件为 YAML，支持 `{ env: "VAR_NAME" }` 语法从环境变量读取敏感值。

```yaml
# conf/urpool.yaml
server:
  listen: "0.0.0.0:8080"
  public_base: "http://127.0.0.1:8080"   # 生成外部链接时使用
  ui:
    theme: "pixel-cyber"                 # 像素赛博主题
    scanlines: true

pool:
  pool_size: 32            # 目标卡池容量
  refill_threshold: 8      # 低于该水位触发自动补池
  rotate_interval: "5m"    # 轮替周期
  max_age: "6h"            # 单张卡最长存活时间
  min_health: 60           # 健康分低于该值优先淘汰

draw:
  source_accounts:         # 抽卡账号：只做抽取/领取，不做消费
    - label: "draw-a"
      token: { env: "UR_DRAW_A" }
      weight: 1
    - label: "draw-b"
      token: { env: "UR_DRAW_B" }
      weight: 1
  concurrency: 2
  interval: "20s"

use:
  consumer:                # 使用账号：只做兑换/绑定，不参与抽卡轮次
    label: "use-main"
    token: { env: "UR_USE" }
  concurrency: 1
  interval: "15s"

ratelimit:
  backoff:
    base: "1s"
    factor: 2
    max: "5m"
    jitter: 0.2
  respect_retry_after: true
  pause_all_on_burst: true   # 连续 429 时全局短暂让位

health:
  check_interval: "60s"
  timeout: "8s"
  probation: 3             # 连续失败达 N 次进入观察态

subscription:
  path: "/sub/clash"       # 固定不变
  format: "clash"
  name: "URpool-X"
  refresh: "30s"           # 订阅内容刷新间隔
  key: { env: "SUB_KEY" }  # 可选：访问订阅需要的钥匙

storage:
  driver: "sqlite"
  path: "./data/urpool.db"
```

### 关键配置速查

| 字段 | 作用 | 建议值 |
| --- | --- | --- |
| `pool.pool_size` | 卡池目标容量 | 按客户端并发需求设置，16–64 |
| `pool.refill_threshold` | 自动补池触发水位 | 约 `pool_size` 的 1/4 |
| `pool.rotate_interval` | 轮替节奏 | 3–10 分钟 |
| `draw.interval` | 抽卡节拍 | 与账号配额匹配，宁慢勿快 |
| `ratelimit.backoff.max` | 退避上限 | 不超过 5 分钟 |
| `subscription.refresh` | 订阅刷新间隔 | 30–120 秒 |

> 配置改动支持热重载，修改 `conf/urpool.yaml` 后无需重启。

---

## Clash 订阅

订阅入口是**固定链接**，无论卡池怎么轮替，链接本身永不改变：

```
<public_base>/sub/clash
```

启用订阅钥匙后：

```
<public_base>/sub/clash?key=<SUB_KEY>
```

### 客户端导入

1. 打开 Clash / Mihomo 客户端的「订阅」页面
2. 粘贴上述固定链接
3. 设置自动更新间隔（建议 5–10 分钟，与 `subscription.refresh` 协调）

### 订阅行为说明

- **链接恒定**：服务端在每次请求时把当前卡池渲染成 Clash 配置，客户端无需重新导入。
- **健康过滤**：健康分低于 `min_health` 或处于观察态的线路不会出现在订阅里。
- **名称稳定**：节点名称按索引生成，避免因卡池轮替导致规则失配。
- **格式**：当前提供 `clash`，可扩展其他格式的导出器。

---

## 抽卡与轮替机制

### 双账号分离

| 角色 | 只做 | 不做 | 失效影响 |
| --- | --- | --- | --- |
| 抽卡账号 | 抽取、领取额度 | 绑定、兑换 | 仅影响补池速度 |
| 使用账号 | 兑换、绑定生效 | 抽取、领取 | 仅影响新卡上架 |

两边各有一套节拍器与限流计数器——这就是“分离”的意义：**一条通道触顶，另一条仍可推进**。

### 自动补池

```
水位 = 卡池中当前可用卡数
if 水位 < refill_threshold:
    触发补池 → 目标补齐到 pool_size
```

### 自动轮替

- 每 `rotate_interval` 扫描一轮
- 超过 `max_age` 的卡强制退役
- 健康分垫底的卡提前淘汰
- 淘汰瞬间由补池器接力，保证池子不断供

### 状态流转

```
   抽取            绑定             可用
Drawer ──▶ 候选 ──▶ Binder ──▶ [ Pool ] ──▶ Exporter ──▶ 订阅
                          ▲        │
                          │        ▼
                          └──── 健康守卫（低分 / 超龄 → 退役）
```

---

## 限流退避

URpool-X 采用统一的退避策略，任何上游 429 / 冷却信号都会进入退避调度：

| 阶段 | 行为 |
| --- | --- |
| 第 1 次触发 | 等待 `base`，带 `jitter` 抖动，避免多账号同步撞墙 |
| 连续触发 | 按 `factor` 指数增长，封顶 `max` |
| 收到 `Retry-After` | 直接采纳服务端给出的等待时长 |
| 突发命中 | `pause_all_on_burst=true` 时全局短暂让位，保护账号 |

UI 会在控制台右上角显示当前退避状态与剩余时间——看到红色倒计时，请先别手动干预。

---

## FAQ

**Q：卡池空了怎么办？**
A：低于 `refill_threshold` 会立即触发自动补池。若持续为空，先看抽卡账号是否处于退避状态，再检查账号配额。

**Q：订阅链接会变吗？**
A：不会。`/sub/clash` 是固定入口，服务端负责把内容映射到最新池，客户端只需定期拉取。

**Q：为什么非要拆成两个账号？**
A：抽卡和使用是两个不同的调用节奏与配额池。混在一起时，一方的限流会串扰另一方；拆开之后两者互不相干，也让排障更直接。

**Q：轮替会不会造成客户端“断线闪断”？**
A：轮替是分批进行的，订阅内容在刷新点原子替换，客户端按自身更新周期连接。建议把客户端更新间隔调到与 `subscription.refresh` 相近。

**Q：健康分是怎么算的？**
A：成功率、平均延迟、连续失败次数加权得出，满分 100。低于 `min_health` 的线下线观察，连续成功后会回到池中。

**Q：重启会丢数据吗？**
A：不会。卡池与账号状态落在 SQLite，重启后从上次状态继续。

**Q：可以只跑抽卡不对外提供订阅吗？**
A：可以。把 `subscription` 段留空即可，其余功能照常运行。

**Q：支持多套卡池吗？**
A：当前版本单一卡池模型；如需多池，可部署多实例并分别使用不同的 `subscription.path`。

**Q：控制台打不开 / 样式异常？**
A：确认 `server.listen` 未被占用、`public_base` 配置正确；像素主题需要加载 `assets/` 下的静态资源，请确认挂载路径完整。

---

## 贡献与许可

欢迎提交 Issue 与 PR：

- 修复 bug、补充健康检查策略、增加订阅导出格式
- 提 PR 前请先跑一遍本地自检脚本
- 提交信息建议采用 `feat:` / `fix:` / `docs:` 前缀

本项目基于 [MIT License](LICENSE) 开源。
```