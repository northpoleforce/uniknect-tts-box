# tts_cms_server.py - 零第三方依赖 TTS 天气/签到播报盒远程 CMS 服务器（HTTP API + MQTT 双向桥接）

import argparse
import json
import os
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

SERVER_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.abspath(os.path.join(SERVER_DIR, ".."))
if SERVER_DIR not in sys.path:
    sys.path.insert(0, SERVER_DIR)
TTS_MOD_DIR = os.path.join(ROOT_DIR, "micropython", "tts_box")
if TTS_MOD_DIR not in sys.path:
    sys.path.insert(0, TTS_MOD_DIR)

import tts_weather
from mqtt_lite import MQTTLiteClient
from tts_cms_core import CITY_PRESETS, WELCOME_PRESETS, TTSCMSStore

WEB_HTML_PATH = os.path.abspath(os.path.join(SERVER_DIR, "..", "web", "tts_box.html"))


def fetch_open_meteo_https(lat, lon, city="上海", timeout=10):
    """服务端通过 HTTPS 从 Open-Meteo 官方接口拉取标准天气字典（供 CMS 协助中继）。"""
    url = tts_weather.build_open_meteo_url(lat, lon, use_https=True)
    req = urllib.request.Request(url, headers={"User-Agent": "UniKnect-TTSBox-CMS/1.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8"))
    return tts_weather.parse_open_meteo_payload(data, city=city, lat=lat, lon=lon, tz_offset_h=8)


def _parse_broker_spec(spec, default_port=1883):
    text = str(spec or "").strip()
    if not text:
        return None
    if ":" in text:
        host, port_str = text.rsplit(":", 1)
        return host.strip(), int(port_str.strip())
    return text, int(default_port)


class TTSCMSBridge:
    """将 MQTT 设备上下行主题与 SQLite 存储、Web CMS API 绑定（支持多 Broker 并发监听）。"""

    def __init__(
        self,
        store,
        broker="broker.emqx.io",
        port=1883,
        topic_prefix="uniknect/tts_box",
        username=None,
        password=None,
        enable_mqtt=True,
        extra_brokers=None,
        public_url="",
    ):
        self.store = store
        self.broker = broker
        self.port = int(port)
        self.topic_prefix = topic_prefix.rstrip("/")
        self.public_url = str(public_url or "").strip()
        self.mqtt_status = {"connected": False, "detail": "initializing"}
        self.mqtt = None
        self.clients = []
        self._client_status = {}
        self._device_broker = {}
        self._recent_lock = threading.Lock()
        self._recent_msgs = {}

        if enable_mqtt:
            specs = [(self.broker, self.port)]
            for raw in (extra_brokers or []):
                for item in str(raw).split(","):
                    parsed = _parse_broker_spec(item, 1883)
                    if parsed and parsed not in specs:
                        specs.append(parsed)

            ts_tag = int(time.time()) % 100000
            for idx, (b_host, b_port) in enumerate(specs):
                label = f"{b_host}:{b_port}"
                cid = f"tts_cms_{ts_tag}_{idx}"
                cli = MQTTLiteClient(
                    client_id=cid,
                    host=b_host,
                    port=b_port,
                    username=username if idx == 0 else None,
                    password=password if idx == 0 else None,
                    keepalive=45,
                )
                self._client_status[label] = {"broker": label, "connected": False, "detail": "initializing"}
                cli.on_message = lambda t, p, _lbl=label: self._on_mqtt_message(t, p, broker_label=_lbl)
                cli.on_status = lambda ok, detail, _lbl=label: self._on_mqtt_status(ok, detail, broker_label=_lbl)
                self.clients.append((label, cli))
            if self.clients:
                self.mqtt = self.clients[0][1]

    def broker_summary(self):
        return [dict(v) for v in self._client_status.values()]

    def start(self):
        topics = [
            f"{self.topic_prefix}/+/state",
            f"{self.topic_prefix}/+/event",
        ]
        for _, cli in self.clients:
            cli.start_background(topics)

    def stop(self):
        for _, cli in self.clients:
            cli.stop()

    def _refresh_overall_status(self):
        if not self._client_status:
            self.mqtt_status = {"connected": False, "detail": "disabled"}
            return
        connected_labels = [lbl for lbl, st in self._client_status.items() if st["connected"]]
        if connected_labels:
            self.mqtt_status = {"connected": True, "detail": ", ".join(connected_labels)}
        else:
            details = [f"{lbl}: {st['detail']}" for lbl, st in self._client_status.items()]
            self.mqtt_status = {"connected": False, "detail": "; ".join(details)}

    def _on_mqtt_status(self, ok, detail, broker_label=""):
        lbl = broker_label or f"{self.broker}:{self.port}"
        self._client_status[lbl] = {"broker": lbl, "connected": bool(ok), "detail": str(detail)}
        self._refresh_overall_status()
        print(f"[CMS-MQTT][{lbl}] connected={ok} ({detail})")

    def _on_mqtt_message(self, topic, payload, broker_label=""):
        parts = topic.split("/")
        if len(parts) < 3:
            return
        kind = parts[-1]
        device_id = parts[-2]
        if broker_label:
            self._device_broker[device_id] = broker_label

        # 短时去重：避免同一条事件经多 Broker 重复写入
        now = time.monotonic()
        sig = (device_id, kind, payload)
        with self._recent_lock:
            stale = [k for k, t0 in self._recent_msgs.items() if now - t0 > 1.5]
            for k in stale:
                self._recent_msgs.pop(k, None)
            if sig in self._recent_msgs:
                return
            self._recent_msgs[sig] = now

        try:
            data = json.loads(payload.decode("utf-8", errors="replace"))
        except Exception as e:
            print(f"[CMS-MQTT] bad json on {topic}: {e}")
            return
        if not isinstance(data, dict):
            return
        if kind == "state":
            self.store.upsert_state(device_id, data)
        elif kind == "event":
            self.store.record_event(device_id, data)
            if data.get("type") == "weather_req":
                threading.Thread(
                    target=self._fulfill_weather_relay,
                    args=(
                        device_id,
                        data.get("lat", 31.2304),
                        data.get("lon", 121.4737),
                        data.get("city", "上海"),
                        bool(data.get("play", False)),
                    ),
                    daemon=True,
                ).start()

    def _fulfill_weather_relay(self, device_id, lat, lon, city, play=False):
        try:
            w = fetch_open_meteo_https(lat, lon, city=city)
            self.send_command(device_id, {"cmd": "push_weather", "weather": w, "play": play})
            print(f"[CMS-WEATHER] relayed {city} {w['weather_text']} {w['temp']}C -> {device_id}")
        except Exception as e:
            print(f"[CMS-WEATHER] relay err for {device_id}: {e}")

    def send_command(self, device_id, cmd_payload):
        topic = f"{self.topic_prefix}/{device_id}/cmd"
        published_to = []
        errs = []
        body = json.dumps(cmd_payload, ensure_ascii=False).encode("utf-8")

        preferred = self._device_broker.get(device_id)
        targets = []
        if preferred:
            targets = [(lbl, cli) for lbl, cli in self.clients if lbl == preferred and cli.connected]
        if not targets:
            targets = [(lbl, cli) for lbl, cli in self.clients if cli.connected]

        for lbl, cli in targets:
            try:
                cli.publish(topic, body, qos=0, retain=False)
                published_to.append(lbl)
            except Exception as e:
                errs.append(f"{lbl}: {e}")

        published = len(published_to) > 0
        err = "" if published else ("; ".join(errs) if errs else "MQTT broker not connected")
        self.store.record_command(device_id, cmd_payload, published=published)
        return {
            "ok": published,
            "topic": topic,
            "published": published,
            "brokers": published_to,
            "error": err,
            "payload": cmd_payload,
        }


def make_handler(bridge):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def _send_json(self, code, obj):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_html(self, path, head_only=False):
            try:
                with open(path, "rb") as f:
                    data = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                if not head_only:
                    self.wfile.write(data)
            except FileNotFoundError:
                self._send_json(404, {"error": f"HTML not found: {path}"})

        def do_HEAD(self):
            parsed = urlparse(self.path)
            if parsed.path in ("/", "/index.html", "/tts_box.html"):
                return self._send_html(WEB_HTML_PATH, head_only=True)
            if parsed.path in ("/api/health", "/api/devices", "/api/state", "/api/events", "/api/presets"):
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.end_headers()
                return
            self.send_response(404)
            self.end_headers()

        def do_OPTIONS(self):
            self.send_response(405)
            self.end_headers()

        def do_GET(self):
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)

            if parsed.path in ("/", "/index.html", "/tts_box.html"):
                return self._send_html(WEB_HTML_PATH)

            if parsed.path == "/api/health":
                return self._send_json(
                    200,
                    {
                        "ok": True,
                        "service": "quectel-tts-box",
                        "public_url": bridge.public_url,
                        "broker": f"{bridge.broker}:{bridge.port}",
                        "brokers": bridge.broker_summary(),
                        "topic_prefix": bridge.topic_prefix,
                        "mqtt": bridge.mqtt_status,
                        "ts": int(time.time()),
                    },
                )

            if parsed.path == "/api/devices":
                return self._send_json(
                    200,
                    {
                        "mqtt": bridge.mqtt_status,
                        "broker": f"{bridge.broker}:{bridge.port}",
                        "brokers": bridge.broker_summary(),
                        "topic_prefix": bridge.topic_prefix,
                        "devices": bridge.store.list_devices(),
                    },
                )

            if parsed.path == "/api/state":
                dev = qs.get("device_id", ["tts_box_01"])[0]
                st = bridge.store.get_state(dev)
                return self._send_json(
                    200,
                    {
                        "device_id": dev,
                        "found": st is not None,
                        "mqtt": bridge.mqtt_status,
                        "state": st,
                    },
                )

            if parsed.path == "/api/events":
                dev = qs.get("device_id", [None])[0]
                limit = int(qs.get("limit", ["40"])[0])
                return self._send_json(
                    200,
                    {
                        "events": bridge.store.list_events(device_id=dev, limit=limit),
                        "commands": bridge.store.list_commands(device_id=dev, limit=15),
                    },
                )

            if parsed.path == "/api/presets":
                return self._send_json(
                    200,
                    {
                        "cities": CITY_PRESETS,
                        "welcomes": WELCOME_PRESETS,
                    },
                )

            return self._send_json(404, {"error": "not found"})

        def do_POST(self):
            parsed = urlparse(self.path)
            content_type = self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower()
            if content_type != "application/json":
                return self._send_json(415, {"ok": False, "error": "Content-Type must be application/json"})
            try:
                length = int(self.headers.get("Content-Length", "0") or 0)
            except ValueError:
                return self._send_json(400, {"ok": False, "error": "invalid Content-Length"})
            if length < 0 or length > 65536:
                return self._send_json(413, {"ok": False, "error": "request body too large"})
            raw = self.rfile.read(length) if length > 0 else b"{}"
            try:
                body = json.loads(raw.decode("utf-8"))
            except Exception as e:
                return self._send_json(400, {"ok": False, "error": f"invalid json: {e}"})
            if not isinstance(body, dict):
                return self._send_json(400, {"ok": False, "error": "JSON object required"})

            if parsed.path == "/api/command":
                dev = str(body.get("device_id") or "tts_box_01").strip()
                cmd_obj = body.get("payload") if isinstance(body.get("payload"), dict) else dict(body)
                cmd_obj.pop("device_id", None)
                if not cmd_obj.get("cmd"):
                    return self._send_json(400, {"ok": False, "error": "missing cmd"})
                res = bridge.send_command(dev, cmd_obj)
                return self._send_json(200 if res["ok"] else 503, res)

            return self._send_json(404, {"error": "not found"})

    return Handler


def create_server(
    host="127.0.0.1",
    port=8089,
    db_path="tts_cms.db",
    broker="broker.emqx.io",
    mqtt_port=1883,
    topic_prefix="uniknect/tts_box",
    enable_mqtt=True,
    extra_brokers=None,
    public_url="",
):
    store = TTSCMSStore(db_path=db_path)
    bridge = TTSCMSBridge(
        store=store,
        broker=broker,
        port=mqtt_port,
        topic_prefix=topic_prefix,
        enable_mqtt=enable_mqtt,
        extra_brokers=extra_brokers,
        public_url=public_url,
    )
    bridge.start()
    httpd = ThreadingHTTPServer((host, int(port)), make_handler(bridge))
    return httpd, bridge, store


def main():
    parser = argparse.ArgumentParser(description="UniKnect TTS 天气/签到播报盒 远程 CMS 控制台后端")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8089)
    parser.add_argument("--db", default=os.path.join(SERVER_DIR, "tts_cms.db"))
    parser.add_argument("--broker", default="broker.emqx.io")
    parser.add_argument("--mqtt-port", type=int, default=1883)
    parser.add_argument("--extra-broker", action="append", default=[], help="额外监听的 MQTT Broker (host:port)，可重复传入")
    parser.add_argument("--public-url", default="", help="云端对外 HTTPS 地址，仅用于健康检查展示")
    parser.add_argument("--topic-prefix", default="uniknect/tts_box")
    parser.add_argument("--no-mqtt", action="store_true")
    args = parser.parse_args()

    httpd, bridge, store = create_server(
        host=args.host,
        port=args.port,
        db_path=args.db,
        broker=args.broker,
        mqtt_port=args.mqtt_port,
        topic_prefix=args.topic_prefix,
        enable_mqtt=not args.no_mqtt,
        extra_brokers=args.extra_broker,
        public_url=args.public_url,
    )
    print(f"[TTS-CMS] Web UI listening on http://{args.host}:{args.port}")
    if args.public_url:
        print(f"[TTS-CMS] Public URL: {args.public_url}")
    print(f"[TTS-CMS] MQTT brokers={[lbl for lbl, _ in bridge.clients]} prefix={args.topic_prefix}")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[TTS-CMS] Shutting down...")
    finally:
        httpd.shutdown()
        httpd.server_close()
        bridge.stop()
        store.close()


if __name__ == "__main__":
    main()
