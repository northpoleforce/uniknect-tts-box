#!/usr/bin/env bash
# scripts/tts_box.sh - UniKnect Gen1 Pro TTS 天气/签到播报盒 一键刷入、启动、验收与监控工具

set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PORT="${TTS_PORT:-/dev/ttyACM0}"
BAUD="${TTS_BAUD:-115200}"
CMS_HOST="${TTS_CMS_HOST:-0.0.0.0}"
CMS_PORT="${TTS_CMS_PORT:-8089}"
MQTT_BROKER="${TTS_MQTT_BROKER:-broker.emqx.io}"
MQTT_PORT="${TTS_MQTT_PORT:-1883}"

get_lan_ip() {
  hostname -I 2>/dev/null | awk '{print $1}' || echo "127.0.0.1"
}

usage() {
  cat <<EOF
UniKnect TTS 天气/签到播报盒 一键运维脚本

用法:
  ./scripts/tts_box.sh <命令> [参数]

核心命令:
  up                一键自动刷入最新固件 -> 软复位自启 -> 拉起远程 CMS 控制台（最常用）
  flash             一键将最新固件刷入开发板 /flash 并软复位上电自启（支持等待按 RESET）
  start             仅启动远程 CMS 后端与 Web 控制台（默认端口 ${CMS_PORT}）
  verify [mode]     运行自动验收脚本: mode 可选 all(默认) | software | hardware
  monitor           实时查看开发板串口运行日志（Ctrl-C 仅退出监听，不停止板子）
  sim               无实体板卡一键演示：同时拉起 CMS 后端 + 虚拟播报盒仿真器
  doctor            环境、串口权限、Python 依赖与 MQTT 连通性一键诊断

常用环境变量（可按需覆盖）:
  TTS_PORT=/dev/ttyACM0   TTS_CMS_PORT=8089   TTS_MQTT_BROKER=broker.emqx.io

示例:
  ./scripts/tts_box.sh up
  ./scripts/tts_box.sh verify software
  ./scripts/tts_box.sh verify hardware
  TTS_CMS_PORT=9000 ./scripts/tts_box.sh start
EOF
}

cmd_doctor() {
  echo "=== [DOCTOR] TTS 播报盒环境与连接体检 ==="
  echo "项目目录: ${ROOT_DIR}"
  echo -n "Python3 : "; python3 --version
  if python3 -c "import serial" 2>/dev/null; then
    echo "pyserial: ✅ 已安装"
  else
    echo "pyserial: ❌ 未安装（请运行: pip install pyserial）"
  fi
  if python3 -m pytest --version >/dev/null 2>&1; then
    echo "pytest  : ✅ 已安装"
  else
    echo "pytest  : ⚠️ 未安装（仅影响单元测试）"
  fi
  if [[ -e "${PORT}" ]]; then
    ls -l "${PORT}"
    if [[ -r "${PORT}" && -w "${PORT}" ]]; then
      echo "串口权限: ✅ ${PORT} 可读写"
    else
      echo "串口权限: ❌ 无读写权限，请执行: sudo setfacl -m u:${USER}:rw ${PORT}"
    fi
  else
    echo "串口设备: ⚠️ 未检测到 ${PORT}（请检查 NUCLEO CN1 Micro-USB 是否已接入）"
  fi
  python3 - "${MQTT_BROKER}" "${MQTT_PORT}" <<'PY'
import socket, sys
host, port = sys.argv[1], int(sys.argv[2])
try:
    s = socket.create_connection((host, port), timeout=6)
    s.close()
    print(f"MQTT连通: ✅ 本机可直连 {host}:{port}")
except Exception as e:
    print(f"MQTT连通: ⚠️ 本机直连 {host}:{port} 失败 ({e})")
    print("          提示: 若本机开启了 TUN/透明代理拦截了 1883 端口，请为该域名放行直连或更换可达 Broker。")
PY
}

cmd_flash() {
  echo "=== [FLASH] 正在自动刷入 micropython/tts_box 固件至 ${PORT} ==="
  python3 "${ROOT_DIR}/tools/deploy_tts_box.py" \
    --port "${PORT}" \
    --baud "${BAUD}" \
    --wait-reset \
    --reboot
  echo "✅ 固件已刷入并触发软复位，开发板 main.py 正在自动联网并播报。"
}

cmd_start() {
  local lan_ip
  lan_ip="$(get_lan_ip)"
  echo "=== [CMS] 启动远程 CMS 控制台 ==="
  echo "  电脑访问: http://127.0.0.1:${CMS_PORT}"
  echo "  手机访问: http://${lan_ip}:${CMS_PORT}  (手机与电脑在同一局域网下直接打开)"
  echo "  MQTT配置: ${MQTT_BROKER}:${MQTT_PORT}"
  echo "  按 Ctrl-C 停止服务"
  exec python3 "${ROOT_DIR}/server/tts_cms_server.py" \
    --host "${CMS_HOST}" \
    --port "${CMS_PORT}" \
    --broker "${MQTT_BROKER}" \
    --mqtt-port "${MQTT_PORT}"
}

cmd_up() {
  cmd_flash
  echo ""
  cmd_start
}

cmd_verify() {
  local mode="${1:-all}"
  python3 "${ROOT_DIR}/tools/verify_tts_box.py" \
    --mode "${mode}" \
    --port "${PORT}" \
    --baud "${BAUD}" \
    --broker "${MQTT_BROKER}" \
    --mqtt-port "${MQTT_PORT}" \
    --wait-reset
}

cmd_monitor() {
  echo "=== [MONITOR] 监听开发板串口日志 ${PORT} @ ${BAUD}bps（按 Ctrl-C 退出监听）==="
  python3 - "${PORT}" "${BAUD}" <<'PY'
import serial, sys, time
port, baud = sys.argv[1], int(sys.argv[2])
ser = serial.Serial(port, baud, timeout=0.2)
try:
    while True:
        data = ser.read(256)
        if data:
            sys.stdout.write(data.decode("utf-8", errors="replace"))
            sys.stdout.flush()
except KeyboardInterrupt:
    print("\n[MONITOR] 已退出串口监听。")
finally:
    ser.close()
PY
}

cmd_sim() {
  local lan_ip
  lan_ip="$(get_lan_ip)"
  echo "=== [SIM] 无硬件一键演示模式（CMS + 虚拟 TTS 播报盒）==="
  echo "  控制台地址: http://127.0.0.1:${CMS_PORT} (局域网: http://${lan_ip}:${CMS_PORT})"
  python3 "${ROOT_DIR}/server/tts_cms_server.py" \
    --host "${CMS_HOST}" \
    --port "${CMS_PORT}" \
    --broker "${MQTT_BROKER}" \
    --mqtt-port "${MQTT_PORT}" &
  CMS_PID=$!
  trap 'kill ${CMS_PID} 2>/dev/null || true' EXIT INT TERM
  sleep 1.2
  python3 "${ROOT_DIR}/server/simulate_tts_box.py" \
    --device-id tts_box_sim \
    --broker "${MQTT_BROKER}" \
    --port "${MQTT_PORT}"
}

main() {
  local sub="${1:-help}"
  shift || true
  case "${sub}" in
    up)       cmd_up "$@" ;;
    flash)    cmd_flash "$@" ;;
    start)    cmd_start "$@" ;;
    verify)   cmd_verify "$@" ;;
    monitor)  cmd_monitor "$@" ;;
    sim)      cmd_sim "$@" ;;
    doctor)   cmd_doctor "$@" ;;
    help|-h|--help) usage ;;
    *)
      echo "未知命令: ${sub}"
      usage
      exit 1
      ;;
  esac
}

main "$@"
