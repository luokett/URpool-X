# URpool

**URnetwork 家宽卡池。** 双账号分离：抽卡号负责抽卡补池，主号负责使用，抽卡不打断上网。

> 当前版本为干净重写：保留原有 HTTP API、Clash 订阅格式与 `URNODE_*` 部署方式，重新实现后端逻辑与像素赛博风格前端（像素描边、霓虹、扫描线、抽卡像素翻牌动效；无闪烁/glitch 文字）。

## 功能

- 卡池 10 张，入池门槛 ≥7 Mbps，锁定 provider（不只锁城市，防换户）
- 综合排名：网速为主、延迟为辅；当前节点掉线自动轮替到下一名
- 测速校验 HTTP 状态与下载完整性，失败样本不会污染速度排名
- 自动补池：池内少于 7 张时抽卡号自动抽，满 10 张停；7 天过期清理、IP/provider 去重
- 限流退避：URnetwork 每分钟新建代理上限 5 个，触发后自动等待重试，不删卡；切换失败会恢复原节点
- Clash 订阅链接固定，内容随节点更新；订阅生成异常时返回带 Content-Length 的 503，不会 EOF
- 控制台四页：总览 / 卡池 / 订阅 / 系统；朋友端两页：节点挑选 / 我的订阅与教程；移动端适配
- 订阅页同时提供「我的订阅（自用）」与「朋友分享」固定链接，复制一次即可自动更新，无需重复手动复制
- 订阅规则内置控制台/监控域名直连、国内直连、AI 分流与 UDP 屏蔽，复制链接即可导入使用
- 像素赛博 UI：像素字体/描边、霓虹配色、扫描线、抽卡像素翻牌动效（无闪烁文字）

## 快速开始

```bash
git clone https://github.com/luokett/URpool.git
cd URpool
URNODE_HOME="$PWD/../urpool-data" URNODE_BIND=0.0.0.0 URNODE_PORT=18300 \
  URNODE_PUBLIC=https://node.example.com python3 app.py
```

初始口令在 `urpool-data/web_token`。登录后接入两个 URnetwork 账号：

1. 主号（别名 `google`）：实际使用的节点
2. 抽卡号（别名 `pool`）：只抽卡，不进订阅

API Key 在 ur.io 账号页创建（`urn_` 开头）。

## 环境变量

- `URNODE_HOME`：数据目录（数据库、`keys.json`、令牌文件），默认 `/opt/urnode`
- `URNODE_PORT`：监听端口，默认 `18300`
- `URNODE_BIND`：监听地址，默认 `127.0.0.1`
- `URNODE_PUBLIC`：对外访问地址（用于订阅链接与 Cookie 安全判断）
- `URNODE_CERT_DOMAIN` / `URNODE_REF_NAME` / `URNODE_REF_LAT` / `URNODE_REF_LON` / `URNODE_REF_TZ` / `URNODE_KOMARI_URL`：可选

## 测试

```bash
python3 -m py_compile app.py test_urpool_fixes.py
python3 -B test_urnode_local.py
python3 -B test_urpool_fixes.py
```

## 说明

- 免费档每号 1 个活代理，所以抽卡与使用必须分号
- 订阅规则已自动把控制台/监控域名设为直连，复制链接即可使用
- 数据目录含 API Key 与订阅令牌，务必备份且不要公开
- 不写死个人域名，不提交密钥；部署脚本 `deploy.sh` 保持兼容

## 来源

功能思路来自 [URNode](https://github.com/jmwangde3/urnode)（MIT），保留原版权声明；URpool 为独立重写实现，增加双账号卡池、自动补池轮替、限流退避与像素赛博界面。
