#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REMOTE_HOST="${1:-${TTS_SSH_HOST:-}}"
HTTPS_DOMAIN="${2:-${TTS_HTTPS_DOMAIN:-}}"
EXTRA_BROKER="${3:-${TTS_EXTRA_BROKER:-}}"

if [[ -z "$REMOTE_HOST" || -z "$HTTPS_DOMAIN" ]]; then
  cat <<EOF
用法: $0 <ssh-host> <https-domain> <extra-broker>

示例:
  $0 my-vps tts.example.com none
  $0 root@203.0.113.10 203-0-113-10.sslip.io private-broker.example:1883

也可通过环境变量传入:
  TTS_SSH_HOST=my-vps TTS_HTTPS_DOMAIN=tts.example.com TTS_EXTRA_BROKER=none $0

说明:
  本脚本将服务独立安装到远端 /opt/quectel-tts-box，监听 127.0.0.1:8089，
  并通过 /etc/nginx/snippets/quectel-coexist-tts.conf 挂载到 https://<https-domain>/tts/，
  不干扰同机其他 Web 服务。
EOF
  exit 1
fi

REMOTE_DIR="/opt/quectel-tts-box"
SERVICE_NAME="quectel-tts-box"
BIND_HOST="127.0.0.1"
BIND_PORT="${TTS_CLOUD_PORT:-8089}"
PUBLIC_URL="https://${HTTPS_DOMAIN}/tts/"

echo "=== 部署 TTS 播报盒 HTTPS 共存控制台 -> ${REMOTE_HOST} (${PUBLIC_URL}) ==="

# 每次部署都要求明确选择，避免既有设备因默认值变化而断联。
if [[ "$EXTRA_BROKER" != "none" && ! "$EXTRA_BROKER" =~ ^[a-zA-Z0-9._-]+:[0-9]+$ ]]; then
  echo "[ERROR] 必须显式指定 extra-broker 为 host:port 或 none；先核对既有设备的 Broker" >&2
  exit 1
fi

# 1. 部署前本地静态语法校验
python3 -m py_compile \
  "$ROOT_DIR/micropython/tts_box/tts_config.py" \
  "$ROOT_DIR/micropython/tts_box/tts_clock.py" \
  "$ROOT_DIR/micropython/tts_box/tts_weather.py" \
  "$ROOT_DIR/server/mqtt_lite.py" \
  "$ROOT_DIR/server/tts_cms_core.py" \
  "$ROOT_DIR/server/tts_cms_server.py"

if command -v node >/dev/null 2>&1; then
  python3 - "$ROOT_DIR/web/tts_box.html" <<'PYEOF'
import re, subprocess, sys
html = open(sys.argv[1], encoding="utf-8").read()
scripts = re.findall(r"<script(?:\s[^>]*)?>(.*?)</script>", html, flags=re.S | re.I)
js = "\n".join(s for s in scripts if s.strip())
p = subprocess.run(["node", "--check"], input=js, text=True, capture_output=True)
if p.returncode != 0:
    sys.stderr.write(p.stderr)
    sys.exit(p.returncode)
PYEOF
  echo "[OK] 本地 Python 与前端 JS 静态语法校验通过"
fi

CTRL_SOCK="/tmp/ssh-quectel-tts-deploy-$$.sock"
SSH_OPTS="-o BatchMode=yes -o ConnectTimeout=25 -o ServerAliveInterval=10 -o ServerAliveCountMax=3 -o ControlMaster=auto -o ControlPath=${CTRL_SOCK} -o ControlPersist=60"
cleanup_ssh() {
  ssh -o ControlPath="${CTRL_SOCK}" -O exit "$REMOTE_HOST" >/dev/null 2>&1 || true
  rm -f "$CTRL_SOCK"
}
trap cleanup_ssh EXIT

for attempt in 1 2 3; do
  if ssh $SSH_OPTS "$REMOTE_HOST" "mkdir -p ${REMOTE_DIR}/data ${REMOTE_DIR}/server ${REMOTE_DIR}/web ${REMOTE_DIR}/micropython/tts_box /etc/nginx/snippets"; then
    break
  fi
  if [ "$attempt" -eq 3 ]; then
    echo "[ERROR] SSH 连接 ${REMOTE_HOST} 连续 3 次失败" >&2
    exit 1
  fi
  echo "[WARN] 第 ${attempt} 次 SSH 握手超时，2 秒后重试..." >&2
  sleep 2
done

# 2. 仅同步 TTS 播报盒自身文件到独立目录
rsync -az -e "ssh $SSH_OPTS" \
  "$ROOT_DIR/server/tts_cms_server.py" \
  "$ROOT_DIR/server/tts_cms_core.py" \
  "$ROOT_DIR/server/mqtt_lite.py" \
  "${REMOTE_HOST}:${REMOTE_DIR}/server/"

rsync -az -e "ssh $SSH_OPTS" \
  "$ROOT_DIR/web/tts_box.html" \
  "${REMOTE_HOST}:${REMOTE_DIR}/web/"

rsync -az -e "ssh $SSH_OPTS" \
  "$ROOT_DIR/micropython/tts_box/tts_config.py" \
  "$ROOT_DIR/micropython/tts_box/tts_clock.py" \
  "$ROOT_DIR/micropython/tts_box/tts_weather.py" \
  "${REMOTE_HOST}:${REMOTE_DIR}/micropython/tts_box/"

# 3. 远端配置 systemd 与独立 Nginx 共存路由片段（nginx -t 失败自动回滚）
ssh $SSH_OPTS "$REMOTE_HOST" bash -s -- "$REMOTE_DIR" "$SERVICE_NAME" "$BIND_HOST" "$BIND_PORT" "$PUBLIC_URL" "$EXTRA_BROKER" <<'REMOTE_EOF'
set -euo pipefail
REMOTE_DIR="$1"
SERVICE_NAME="$2"
BIND_HOST="$3"
BIND_PORT="$4"
PUBLIC_URL="$5"
EXTRA_BROKER="$6"

if ss -tulpn | grep -q ":${BIND_PORT} " && ! systemctl is-active --quiet "${SERVICE_NAME}.service"; then
  echo "[ERROR] 端口 ${BIND_PORT} 已被其他进程占用，中止部署以防冲突" >&2
  ss -tulpn | grep ":${BIND_PORT} " >&2
  exit 1
fi

EXTRA_ARGS=""
if [ -n "$EXTRA_BROKER" ] && [ "$EXTRA_BROKER" != "none" ]; then
  EXTRA_ARGS="--extra-broker ${EXTRA_BROKER}"
fi

cat >/etc/systemd/system/${SERVICE_NAME}.service <<EOF
[Unit]
Description=UniKnect TTS Weather & Check-in Box Backend & Web Console
After=network-online.target mosquitto.service
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=${REMOTE_DIR}/server
ExecStart=/usr/bin/python3 -u ${REMOTE_DIR}/server/tts_cms_server.py --host ${BIND_HOST} --port ${BIND_PORT} --broker 127.0.0.1 --mqtt-port 1883 ${EXTRA_ARGS} --db ${REMOTE_DIR}/data/tts_cms.db --public-url ${PUBLIC_URL}
Restart=always
RestartSec=3
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
EOF

SNIPPET_FILE="/etc/nginx/snippets/quectel-coexist-tts.conf"
BACKUP_FILE=""
if [ -f "$SNIPPET_FILE" ]; then
  BACKUP_FILE="${SNIPPET_FILE}.bak.$$"
  cp "$SNIPPET_FILE" "$BACKUP_FILE"
fi

cat >"$SNIPPET_FILE" <<EOF
# UniKnect TTS 播报盒控制台共存路由（托管于 /tts/，不干扰同机其他站点）
location = /tts {
    return 301 https://\$host/tts/;
}

location ^~ /tts/ {
    if (\$scheme != https) { return 403; }
    proxy_pass http://${BIND_HOST}:${BIND_PORT}/;
    proxy_http_version 1.1;
    proxy_set_header Host \$host;
    proxy_set_header X-Real-IP \$remote_addr;
    proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto \$scheme;
    proxy_read_timeout 60s;
}
EOF

if ! nginx -t; then
  echo "[ERROR] nginx -t 校验失败，正在回滚 ${SNIPPET_FILE}" >&2
  if [ -n "$BACKUP_FILE" ] && [ -f "$BACKUP_FILE" ]; then
    mv "$BACKUP_FILE" "$SNIPPET_FILE"
  else
    rm -f "$SNIPPET_FILE"
  fi
  exit 1
fi
[ -n "$BACKUP_FILE" ] && rm -f "$BACKUP_FILE"

systemctl daemon-reload
systemctl enable "${SERVICE_NAME}.service" >/dev/null 2>&1 || true
systemctl restart "${SERVICE_NAME}.service"
systemctl reload nginx

sleep 2
systemctl is-active --quiet "${SERVICE_NAME}.service"
systemctl is-active --quiet nginx.service
echo "[OK] 远端服务 ${SERVICE_NAME} 与 Nginx 共存路由已启动"
REMOTE_EOF

echo "=== 公网 HTTPS 验活 ==="
curl -fsSI "${PUBLIC_URL}" | head -n 5
echo "--- ${PUBLIC_URL}api/health ---"
curl -fsS "${PUBLIC_URL}api/health"
echo ""
echo "=== 部署与验活完成: ${PUBLIC_URL} ==="
