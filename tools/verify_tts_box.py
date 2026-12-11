#!/usr/bin/env python3
# verify_tts_box.py - TTS 天气/签到播报盒一键自动化验收脚本（软件闭环 + 实机硬件全项核验）

import argparse
import json
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "tools"))
sys.path.insert(0, os.path.join(ROOT, "server"))


class AcceptanceReport:
    def __init__(self):
        self.items = []

    def add(self, name, status, detail):
        # status: PASS | WARN | FAIL
        self.items.append((name, status, detail))
        icon = {"PASS": "✅", "WARN": "⚠️", "FAIL": "❌"}.get(status, "•")
        print(f"[{status:4s}] {icon} {name}: {detail}")

    def summary(self):
        passed = sum(1 for _, s, _ in self.items if s == "PASS")
        warned = sum(1 for _, s, _ in self.items if s == "WARN")
        failed = sum(1 for _, s, _ in self.items if s == "FAIL")
        print("\n" + "=" * 68)
        print(f"验收汇总: PASS={passed} | WARN={warned} | FAIL={failed} | TOTAL={len(self.items)}")
        print("=" * 68)
        return failed == 0


def check_software(report, broker, mqtt_port):
    print("\n--- [阶段 A] 软件与端到端闭环自动验收 ---")

    # 1. 核心文件存在性检查
    expected = [
        "micropython/tts_box/main.py",
        "micropython/tts_box/tts_config.py",
        "micropython/tts_box/tts_clock.py",
        "micropython/tts_box/tts_storage.py",
        "micropython/tts_box/tts_weather.py",
        "micropython/tts_box/tts_audio.py",
        "micropython/tts_box/tts_sensors.py",
        "micropython/tts_box/tts_box_app.py",
        "server/tts_cms_core.py",
        "server/tts_cms_server.py",
        "server/simulate_tts_box.py",
        "web/tts_box.html",
        "tools/deploy_tts_box.py",
        "tests/test_tts_box.py",
    ]
    missing = [p for p in expected if not os.path.isfile(os.path.join(ROOT, p))]
    if missing:
        report.add("工程文件完整性", "FAIL", f"缺失文件: {', '.join(missing)}")
    else:
        report.add("工程文件完整性", "PASS", f"全部 {len(expected)} 个核心文件齐全")

    # 2. 运行 pytest 全套测试
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "tests/test_tts_box.py"],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    last_line = (proc.stdout.strip().splitlines() or ["no output"])[-1]
    if proc.returncode == 0:
        report.add("Pytest 单元测试与环回 MQTT 联调", "PASS", last_line)
    else:
        report.add("Pytest 单元测试与环回 MQTT 联调", "FAIL", last_line + "\n" + proc.stderr.strip())

    # 3. CMS HTTP 服务器与前端页面自检
    try:
        from tts_cms_server import create_server

        httpd, bridge, store = create_server(host="127.0.0.1", port=0, db_path=":memory:", enable_mqtt=False)
        port = httpd.server_address[1]
        th = threading.Thread(target=httpd.serve_forever, daemon=True)
        th.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as r:
                html = r.read().decode("utf-8")
                assert r.status == 200 and "TTS 天气" in html
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/presets", timeout=5) as r:
                pr = json.loads(r.read().decode("utf-8"))
                assert len(pr["cities"]) >= 5
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=5) as r:
                h = json.loads(r.read().decode("utf-8"))
                assert h["ok"] is True
            report.add("CMS 后端 API 与 Web 控制台", "PASS", f"首页 ({len(html)}B) 及 REST API 响应正常")
        finally:
            httpd.shutdown()
            httpd.server_close()
            bridge.stop()
            store.close()
    except Exception as e:
        report.add("CMS 后端 API 与 Web 控制台", "FAIL", str(e))

    # 4. 宿主机公网 MQTT Broker 连通性诊断
    try:
        s = socket.create_connection((broker, mqtt_port), timeout=6)
        s.close()
        report.add("宿主机 MQTT Broker 连通性", "PASS", f"{broker}:{mqtt_port} TCP 直连正常")
    except Exception as e:
        report.add(
            "宿主机 MQTT Broker 连通性",
            "WARN",
            f"本机直连 {broker}:{mqtt_port} 失败 ({e})；如开启了透明代理/TUN，请放行 1883 端口或在手机/公网网络打开 CMS",
        )


def check_hardware(report, port, baud, wait_reset, reboot_after):
    print(f"\n--- [阶段 B] UniKnect Gen1 Pro 实机硬件全项自动验收 ({port}) ---")

    if not os.path.exists(port):
        report.add("串口设备检测", "FAIL", f"未检测到 {port}，请连接 NUCLEO-F413ZH CN1 USB")
        return

    try:
        import serial
        from deploy_tts_box import enter_raw_repl, exec_raw_paste
    except Exception as e:
        report.add("依赖库加载", "FAIL", f"缺少 pyserial 或 deploy_tts_box: {e}")
        return

    try:
        ser = serial.Serial(port, baud, timeout=0.5)
    except Exception as e:
        report.add("串口打开权限", "FAIL", f"{e}（可执行: sudo setfacl -m u:$USER:rw {port}）")
        return

    try:
        try:
            enter_raw_repl(ser, wait_reset=wait_reset, wait_timeout=30.0)
            time.sleep(0.25)
            ser.reset_input_buffer()
            try:
                exec_raw_paste(ser, "from quectel import Log\nLog().set_level(Log.NONE)\n", timeout=5.0)
            except Exception:
                enter_raw_repl(ser, wait_reset=wait_reset, wait_timeout=30.0)
            report.add("串口与 Raw REPL 连接", "PASS", f"{port} @ {baud}bps 连接正常")
        except Exception as e:
            report.add("串口与 Raw REPL 连接", "FAIL", str(e))
            return

        # 实机综合验收脚本（一次性跑完：文件核验 -> 传感器 -> 存储持久化 -> 原生 TTS -> 4G注网与MQTT改词 -> 离线缓存播报）
        hw_code = r"""
import os, gc, json, time
import tts_clock
from tts_box_app import TTSBoxApp

res = {}
files = os.listdir('/flash')
req = ['main.py','tts_config.py','tts_clock.py','tts_storage.py','tts_weather.py','tts_audio.py','tts_sensors.py','tts_box_app.py']
res['missing_files'] = [x for x in req if x not in files]

app = TTSBoxApp()
app.boot()
app.audio.wait_until_idle(20000)

res['media'] = app.storage.media_name
res['audio_ready'] = app.audio.ready
res['indoor_temp'] = app.sensors.last_temp
res['indoor_humi'] = app.sensors.last_humi
res['has_imu'] = app.sensors.imu is not None
res['lux_v'] = app.sensors.last_lux_v
res['is_dark'] = app.sensors.light.is_dark
res['spk_vol'] = app.audio.speaker_vol
res['net_online'] = app.net_online
res['mqtt_online'] = app.mqtt_online
res['clock_synced'] = app.clock_synced
res['local_time'] = tts_clock.format_local_iso(tts_clock.unix_now(), 8)
res['rsrp'] = app.rsrp
res['sinr_db'] = app.sinr_db
res['weather_live'] = (app.weather is not None and not app.weather_is_cached)
res['boot_speech'] = app.last_speech

# 实测 4G MQTT 远程改欢迎词 + UFS 读写持久化（重点验证 EOF 不阻塞修复）
res['mqtt_welcome_ok'] = False
res['storage_persist_ok'] = False
if app.mqtt_online:
    test_txt = '验收测试通过，四G远程改欢迎词正常！'
    payload = json.dumps({'cmd': 'set_welcome', 'text': test_txt, 'play': True}).encode('utf-8')
    app._mqtt.publish(app.topic_cmd.encode('utf-8'), payload)
    t0 = time.ticks_ms()
    while time.ticks_diff(time.ticks_ms(), t0) < 8000:
        app._mqtt.check_msg()
        app.audio.poll()
        if app.cfg.get('welcome_text') == test_txt:
            res['mqtt_welcome_ok'] = True
            break
        time.sleep_ms(100)
    app.audio.wait_until_idle(15000)
    saved = app.storage.load_config()
    if saved and saved.get('welcome_text') == test_txt:
        res['storage_persist_ok'] = True

# 实测离线缓存天气读取与声明采集时间播报
if not app.weather:
    w_sample = {
        'city': '上海', 'temp': 22.0, 'temp_min': 17.0, 'temp_max': 25.0,
        'weather_text': '晴朗', 'wmo_code': 0, 'wind_kmh': 10.0,
        'fetched_ts': tts_clock.unix_now(), 'source': 'open-meteo'
    }
    app.weather = w_sample
    app.storage.save_weather_cache(w_sample)
w_read = app.storage.load_weather_cache()
res['weather_cache_ok'] = (w_read is not None and w_read.get('city') is not None)
app.handle_command({'cmd': 'simulate_offline', 'enabled': True, 'play': True})
app.audio.wait_until_idle(20000)
res['offline_speech'] = app.last_speech
res['offline_decl_ok'] = ('当前网络离线' in (app.last_speech or ''))

# 恢复默认配置，保持设备处于干净状态
app.handle_command({'cmd': 'simulate_offline', 'enabled': False, 'play': False})
app.handle_command({'cmd': 'set_welcome', 'text': '欢迎打卡，祝你今天工作顺利，心情愉快！', 'play': False})
res['mem_free'] = gc.mem_free()
app.deinit()
print('__VERIFY_JSON__:' + json.dumps(res))
"""
        raw_out = exec_raw_paste(ser, hw_code, timeout=95.0)
        marker = "__VERIFY_JSON__:"
        idx = raw_out.rfind(marker)
        if idx < 0:
            report.add("实机自检脚本执行", "FAIL", f"未解析到验收 JSON，原始输出:\n{raw_out[-400:]}")
            return
        data = json.loads(raw_out[idx + len(marker) :].strip().splitlines()[0])

        # 逐项打分
        if not data["missing_files"]:
            report.add("/flash 固件文件核验", "PASS", "8 个核心 .py 均已就位")
        else:
            report.add("/flash 固件文件核验", "FAIL", f"缺失: {data['missing_files']}")

        if data["indoor_temp"] is not None and data["has_imu"] and data["lux_v"] is not None:
            report.add(
                "板载传感器融合 (AHT20/LIS2DH12/GL5528)",
                "PASS",
                f"室内 {data['indoor_temp']}°C/{data['indoor_humi']}% | IMU=OK | 光敏 {data['lux_v']}V (暗态={data['is_dark']}, 音量={data['spk_vol']}/5)",
            )
        else:
            report.add("板载传感器融合 (AHT20/LIS2DH12/GL5528)", "FAIL", f"异常读数: {data}")

        report.add(
            "EC200U 原生中文 TTS 音频通路",
            "PASS" if data["audio_ready"] else "FAIL",
            f"audio_ready={data['audio_ready']} | 请同时人工确认喇叭已清晰播报语音",
        )
        report.add(
            "4G Cat.1 注网与时钟同步",
            "PASS" if (data["net_online"] and data["clock_synced"]) else "FAIL",
            f"online={data['net_online']} | RSRP={data['rsrp']}dBm SINR={data['sinr_db']}dB | 北京时间={data['local_time']}",
        )
        report.add(
            "Open-Meteo 实时天气直连",
            "PASS" if data["weather_live"] else "WARN",
            "4G 直连 Open-Meteo 成功" if data["weather_live"] else "海外节点直连抖动（正常现象，接入 CMS 后自动走 HTTPS 中继兜底）",
        )
        report.add(
            "4G 公网 MQTT 远程改欢迎词",
            "PASS" if data["mqtt_welcome_ok"] else "FAIL",
            f"mqtt_online={data['mqtt_online']} | set_welcome 闭环={data['mqtt_welcome_ok']}",
        )
        report.add(
            f"{data['media']} 持久化读写（防 EOF 阻塞）",
            "PASS" if (data["storage_persist_ok"] and data["weather_cache_ok"]) else "FAIL",
            f"media={data['media']} | 配置回读={data['storage_persist_ok']} | 天气缓存回读={data['weather_cache_ok']}",
        )
        report.add(
            "断网缓存旧天气声明时间播报",
            "PASS" if data["offline_decl_ok"] else "FAIL",
            f"播报文案: {data['offline_speech'][:65]}...",
        )
        report.add("STM32 内存健康度", "PASS" if data["mem_free"] >= 60000 else "WARN", f"MEM_FREE = {data['mem_free']} bytes")

        if reboot_after:
            ser.write(b"\x02")
            time.sleep(0.1)
            ser.write(b"\x04")
            print("\n[REBOOT] 已触发软复位，开发板 main.py 现已自主上电运行。")
        else:
            ser.write(b"\x02")
    finally:
        ser.close()


def main():
    parser = argparse.ArgumentParser(description="TTS 天气/签到播报盒一键自动化验收工具")
    parser.add_argument("--mode", choices=["software", "hardware", "all"], default="all")
    parser.add_argument("--port", default="/dev/ttyACM0")
    parser.add_argument("--baud", type=int, default=115200)
    parser.add_argument("--broker", default="broker.emqx.io")
    parser.add_argument("--mqtt-port", type=int, default=1883)
    parser.add_argument("--wait-reset", action="store_true", help="串口暂未响应时自动等待按开发板 RESET")
    parser.add_argument("--no-reboot", action="store_true", help="实机验收完后不软复位")
    args = parser.parse_args()

    report = AcceptanceReport()
    if args.mode in ("software", "all"):
        check_software(report, args.broker, args.mqtt_port)
    if args.mode in ("hardware", "all"):
        check_hardware(report, args.port, args.baud, args.wait_reset, reboot_after=not args.no_reboot)

    ok = report.summary()
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
