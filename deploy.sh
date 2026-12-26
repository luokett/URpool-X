#!/usr/bin/env bash
# URNode 一键部署：把当前目录的程序装到 /opt/urnode，并注册成 systemd 服务。
# 用法：sudo bash deploy.sh
# 使用 sudo 时把环境变量写在 sudo 之后（完整列表见 README）：
#   URNODE_PORT      监听端口，默认 18300
#   URNODE_PUBLIC    控制台对外地址，例如 https://node.example.com（用于生成订阅链接）
#   URNODE_REF_LAT / URNODE_REF_LON / URNODE_REF_TZ / URNODE_REF_NAME   美东目标点（默认华盛顿特区）
set -euo pipefail

[ "$(id -u)" -eq 0 ] || { echo "请用 root 运行：sudo bash deploy.sh"; exit 1; }
command -v python3 >/dev/null || { echo "需要 python3"; exit 1; }
command -v curl >/dev/null || { echo "需要 curl"; exit 1; }
command -v systemctl >/dev/null || { echo "需要使用 systemd 的 Linux 系统"; exit 1; }

SRC="$(cd "$(dirname "$0")" && pwd)"
DST=/opt/urnode
export URNODE_PORT="${URNODE_PORT:-18300}"
export URNODE_PUBLIC="${URNODE_PUBLIC:-http://127.0.0.1:${URNODE_PORT}}"
export URNODE_BIND="${URNODE_BIND:-127.0.0.1}"
export URNODE_HOME="${URNODE_HOME:-$DST}"
[[ "$URNODE_HOME" == "$DST" || "$URNODE_HOME" == /* ]] || { echo "URNODE_HOME 需要绝对路径"; exit 1; }

# 在覆盖现有安装前检查配置。systemd 的 Environment= 会解释空格、引号和 %。
ENV_LINES="$(python3 -B - <<'PY'
import hashlib, ipaddress, os, sqlite3, sys
from urllib.parse import urlsplit

if sys.version_info < (3, 9) or not hasattr(hashlib, 'scrypt'):
    sys.exit('需要支持 scrypt 的 Python 3.9+')
env = os.environ
port = env['URNODE_PORT']
if not port.isascii() or not port.isdigit() or not 1 <= int(port) <= 65535:
    sys.exit('URNODE_PORT 应为 1–65535')
ipaddress.IPv4Address(env['URNODE_BIND'])
url = urlsplit(env['URNODE_PUBLIC'])
if (url.scheme not in ('http', 'https') or not url.hostname or url.username is not None
        or url.path not in ('', '/', '/urnode', '/urnode/') or url.query or url.fragment
        or url.port == 0 or any(c.isspace() for c in env['URNODE_PUBLIC'])):
    sys.exit('URNODE_PUBLIC 请使用完整的 http(s) 地址，路径只支持 / 或 /urnode/')
for key, limit in [('URNODE_REF_LAT',90),('URNODE_REF_LON',180)]:
    if env.get(key) and not -limit <= float(env[key]) <= limit:
        sys.exit(key + ' 超出范围')
for key in ('URNODE_PORT','URNODE_PUBLIC','URNODE_BIND','URNODE_HOME','URNODE_REF_LAT',
            'URNODE_REF_LON','URNODE_REF_TZ','URNODE_REF_NAME','URNODE_CERT_DOMAIN','URNODE_KOMARI_URL'):
    value = env.get(key)
    if not value:
        continue
    if not value.isprintable():
        sys.exit(key + ' 含控制字符')
    value = value.replace('\\', '\\\\').replace('"', '\\"').replace('%', '%%')
    print(f'Environment="{key}={value}"')
PY
)"

install -d -m 700 "$DST"
install -m 700 "$SRC/app.py" "$DST/app.py"
install -m 644 "$SRC/index.html" "$DST/index.html"
install -m 644 "$SRC/qrcode.js" "$DST/qrcode.js"

cat > /etc/systemd/system/urnode.service <<EOF
[Unit]
Description=URNode - URnetwork residential node picker & monitor
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=${DST}
${ENV_LINES}
ExecStart=/usr/bin/python3 -B ${DST}/app.py
Restart=always
RestartSec=5
UMask=0077

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable urnode.service
systemctl restart urnode.service
CHECK_HOST=$URNODE_BIND
if [[ $CHECK_HOST == 0.0.0.0 ]]; then CHECK_HOST=127.0.0.1; fi
for ((i=0; i<30; i++)); do
  if [[ -s "$URNODE_HOME/web_token" ]] && systemctl is-active --quiet urnode.service &&
     curl -q -fs --noproxy '*' --max-time 2 "http://${CHECK_HOST}:${URNODE_PORT}/api/auth/me" | grep -q '"authenticated"'; then
    echo "部署完成。控制台：${URNODE_PUBLIC%/}/"
    echo "首次登录账号留空或填 admin。请在私密终端读取初始口令，登录后立即改密。"
    printf 'sudo cat -- %q && echo\n' "$URNODE_HOME/web_token"
    echo "已改密的安装继续使用自设口令。"
    exit 0
  fi
  sleep 1
done
echo "服务未就绪，请检查 sudo journalctl -u urnode.service -n 50 --no-pager" >&2
exit 1
