# test_tts_box.py - TTS 天气/签到播报盒端到端自动化测试（设备固件模块 + 远程 CMS 后端）

import json
import os
import sys
import threading
import time
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "micropython", "tts_box"))
sys.path.insert(0, os.path.join(ROOT, "server"))

import tts_clock
import tts_weather
from tts_audio import TTSAudioEngine, split_tts_chunks
from tts_box_app import TTSBoxApp
from tts_cms_core import TTSCMSStore
from tts_cms_server import create_server
from tts_sensors import LightHysteresis, TapDetector
from tts_storage import TTSStorage


# -------------------- Mock 硬件与网络辅助类 --------------------

class MemFileBackend:
    def __init__(self, has_sd=True):
        self.has_sd = has_sd
        self.files = {}

    def probe_sd(self):
        return self.has_sd

    def exists(self, path):
        return path in self.files

    def file_size(self, path):
        return len(self.files.get(path, "").encode("utf-8"))

    def write_text(self, path, text):
        self.files[path] = text

    def read_text(self, path, max_bytes=16384):
        if path not in self.files:
            return None
        return self.files[path][:max_bytes]

    def append_line(self, path, text):
        self.files[path] = self.files.get(path, "") + text

    def remove(self, path):
        self.files.pop(path, None)


class FakeAudio:
    TTS_END = 2
    TTS_STOP = 3

    def __init__(self):
        self.cb = None
        self.played = []
        self.spk_vol = 3
        self.tts_vol = 50
        self.tts_spd = 50
        self.stopped = 0

    def init(self, cb):
        self.cb = cb
        return True

    def set_speaker_volume(self, v):
        self.spk_vol = v

    def tts_set_volume(self, v):
        self.tts_vol = v

    def tts_set_speed(self, v):
        self.tts_spd = v

    def tts_play(self, text):
        self.played.append(text)

    def finish_current(self):
        if self.cb:
            self.cb(self.TTS_END)

    def tts_stop(self):
        self.stopped += 1
        if self.cb:
            self.cb(self.TTS_STOP)

    def deinit(self):
        pass


class FakeSensors:
    def __init__(self):
        self.tap = TapDetector(threshold=2.8, cooldown_ms=2500)
        self.light = LightHysteresis(dark_v_on=2.45, dark_v_off=2.15, high_is_dark=True)
        self.last_temp = 25.4
        self.last_humi = 53.0
        self.last_lux_v = 1.50
        self.next_btn = None
        self.next_tap = False
        self.leds = None

    def poll_button(self):
        b = self.next_btn
        self.next_btn = None
        return b

    def poll_tap(self, enabled=True):
        if not enabled:
            return False
        t = self.next_tap
        self.next_tap = False
        return t

    def read_indoor(self):
        return self.last_temp, self.last_humi

    def read_light_voltage(self):
        return self.last_lux_v

    def poll_light(self):
        return self.last_lux_v, self.light.update(self.last_lux_v)

    def set_leds(self, online=False, speaking=False, offline_or_cached=False):
        self.leds = (online, speaking, offline_or_cached)

    def update_lcd(self, **kwargs):
        pass

    def deinit(self):
        pass


class FakeNet:
    def __init__(self, connected=True):
        self._conn = connected

    def is_connected(self):
        return self._conn

    def query_usim(self):
        return True

    def attach(self):
        return self._conn

    def get_signal(self):
        return (-89, 75)


class FakeMQTT:
    def __init__(self):
        self.cb = None
        self.subs = []
        self.pubs = []

    def set_callback(self, cb):
        self.cb = cb

    def subscribe(self, topic):
        self.subs.append(topic)

    def publish(self, topic, payload):
        self.pubs.append((topic.decode("utf-8"), json.loads(payload.decode("utf-8"))))

    def check_msg(self):
        pass

    def inject_cmd(self, topic, cmd_dict):
        if self.cb:
            self.cb(topic.encode("utf-8"), json.dumps(cmd_dict).encode("utf-8"))


class FakeResp:
    def __init__(self, payload, status=200):
        self.status_code = status
        self._payload = payload
        self.closed = False

    def json(self):
        return self._payload

    def close(self):
        self.closed = True


SAMPLE_OPEN_METEO = {
    "latitude": 31.2478,
    "longitude": 121.5,
    "timezone": "Asia/Shanghai",
    "current": {
        "time": "2026-12-05T18:00",
        "temperature_2m": 22.2,
        "relative_humidity_2m": 81,
        "weather_code": 61,
        "wind_speed_10m": 21.5,
    },
    "daily": {
        "time": ["2026-12-05"],
        "temperature_2m_min": [17.5],
        "temperature_2m_max": [25.3],
        "weather_code": [61],
    },
}


# -------------------- 单元测试用例 --------------------

def test_clock_parsing_and_spoken_format():
    dt = tts_clock.parse_http_date("Sat, 05 Dec 2026 10:05:30 GMT")
    assert dt == (2026, 12, 5, 10, 5, 30)
    ts = tts_clock.tuple_to_unix_utc(dt)
    assert tts_clock.format_local_iso(ts, 8) == "2026-12-05 18:05:30"
    assert tts_clock.format_spoken_time(ts, 8) == "12月5日18点05分"
    assert tts_clock.today_mmdd(ts, 8) == "12-05"

    ts2 = tts_clock.parse_local_iso_to_utc("2026-12-05T18:00", 8)
    assert tts_clock.format_spoken_time(ts2, 8) == "12月5日18点整"


def test_weather_parsing_and_offline_cache_declaration():
    resp = FakeResp(SAMPLE_OPEN_METEO)
    w, err = tts_weather.fetch_weather(
        31.23, 121.47, city="上海", http_get=lambda u, **kw: resp
    )
    assert err == ""
    assert resp.closed is True
    assert w["weather_text"] == "小雨"
    assert w["temp"] == 22.2
    assert w["temp_min"] == 17.5 and w["temp_max"] == 25.3

    live_speech = tts_weather.compose_weather_speech(w, indoor_temp=25.4, indoor_humi=53.0, is_cached=False)
    assert "今日上海天气小雨" in live_speech
    assert "出门请记得带伞" in live_speech
    assert "防风" in live_speech
    assert "室内温度25.4度" in live_speech

    w["fetched_ts"] = tts_clock.parse_local_iso_to_utc("2026-12-05T18:00", 8)
    cached_speech = tts_weather.compose_weather_speech(w, indoor_temp=25.4, indoor_humi=53.0, is_cached=True)
    assert "当前网络离线" in cached_speech
    assert "12月5日18点整缓存的上海天气" in cached_speech


def test_audio_chunking_interrupt_and_night_volume():
    long_txt = "早上好，欢迎到岗打卡！" + "今天上海天气晴朗，气温二十五度，非常适合外出活动。" * 6
    chunks = split_tts_chunks(long_txt, max_chars=50)
    assert len(chunks) >= 3
    assert all(len(c) <= 50 for c in chunks)

    eng = TTSAudioEngine(audio_cls=FakeAudio)
    eng._inter_chunk_gap_ms = 0
    assert eng.init() is True
    ok, n_chunks = eng.speak("第一句很长的话，这里用来测试分句播报是否能够依次推进。" * 5, interrupt=True)
    assert ok is True and n_chunks >= 3
    assert all(len(c.encode("utf-8")) <= 110 for c in split_tts_chunks("第一句很长的话，这里用来测试分句播报是否能够依次推进。" * 5))
    assert len(eng._audio.played) == 1
    assert eng.is_speaking is True
    eng._audio.finish_current()
    eng.poll()
    assert len(eng._audio.played) == 2

    # 打断当前播报立即重播新文案
    eng.speak("紧急插播测试。", interrupt=True)
    assert eng._audio.stopped >= 1
    assert eng._audio.played[-1] == "紧急插播测试。"

    # 测试光敏夜间降音量
    cfg = {
        "auto_night_dim": True,
        "day_speaker_vol": 4,
        "day_tts_vol": 80,
        "night_speaker_vol": 1,
        "night_tts_vol": 35,
        "tts_speed": 55,
    }
    assert eng.apply_light_profile(is_dark=True, cfg=cfg) is True
    assert eng.speaker_vol == 1 and eng.tts_vol == 35 and eng.is_night_vol is True
    assert eng.apply_light_profile(is_dark=False, cfg=cfg) is True
    assert eng.speaker_vol == 4 and eng.tts_vol == 80 and eng.is_night_vol is False


def test_sensors_tap_detector_and_light_hysteresis():
    tap = TapDetector(threshold=2.8, cooldown_ms=2000)
    assert tap.update(0.0, 0.0, 9.81, now_ms=1000) is False
    assert tap.update(0.1, 0.0, 9.85, now_ms=1100) is False
    # 模拟敲击瞬态冲击
    assert tap.update(0.0, 0.0, 13.5, now_ms=1200) is True
    # 冷却期内不重复触发
    assert tap.update(0.0, 0.0, 14.0, now_ms=2000) is False
    # 冷却期后再敲击可触发
    assert tap.update(0.0, 0.0, 9.81, now_ms=3000) is False
    assert tap.update(0.0, 0.0, 13.8, now_ms=3300) is True

    # GL5528 实证原理图极性: 暗态电压高 (>=2.45V), 亮态电压低 (<=2.15V)
    lh = LightHysteresis(dark_v_on=2.45, dark_v_off=2.15, high_is_dark=True)
    assert lh.update(1.60) is False
    assert lh.update(2.30) is False  # 未到暗态上限
    assert lh.update(2.60) is True   # 进入夜间降音
    assert lh.update(2.30) is True   # 滞回死区内保持夜间
    assert lh.update(2.05) is False  # 低于亮态下限切回日间


def test_storage_sd_ufs_fallback_and_persistence():
    # SD 卡可用 -> 走 SD:
    b_sd = MemFileBackend(has_sd=True)
    st_sd = TTSStorage(backend=b_sd)
    assert st_sd.media_name == "SD"
    assert st_sd.save_config({"welcome_text": "测试持久化"})
    assert "SD:tts_cfg.json" in b_sd.files
    assert st_sd.load_config()["welcome_text"] == "测试持久化"

    # 无 SD 卡 -> 自动降级 UFS
    b_ufs = MemFileBackend(has_sd=False)
    st_ufs = TTSStorage(backend=b_ufs)
    assert st_ufs.media_name == "UFS"
    st_ufs.save_weather_cache({"city": "上海", "temp": 22.0})
    assert st_ufs.load_weather_cache()["city"] == "上海"
    for i in range(5):
        st_ufs.append_history({"seq": i, "text": f"播报{i}"})
    hist = st_ufs.read_recent_history(limit=3)
    assert len(hist) == 3 and hist[-1]["seq"] == 4


def test_app_full_lifecycle_cms_commands_schedules_and_offline():
    backend = MemFileBackend(has_sd=False)
    storage = TTSStorage(backend=backend)
    audio = TTSAudioEngine(audio_cls=FakeAudio)
    sensors = FakeSensors()
    net = FakeNet(connected=True)
    mqtt = FakeMQTT()

    app = TTSBoxApp(
        storage=storage,
        audio=audio,
        sensors=sensors,
        net=net,
        mqtt_client=mqtt,
        http_get=lambda u, **kw: FakeResp(SAMPLE_OPEN_METEO),
    )
    app.boot()

    # 1. 上电自启自动拉天气 + 自动播报 + 上报 MQTT
    assert app.weather is not None and app.weather_is_cached is False
    assert len(audio._audio.played) >= 1
    assert any(t.endswith("/state") for t, _ in mqtt.pubs)

    # 2. 远程 CMS 修改欢迎词并立刻播报（且持久化）
    mqtt.inject_cmd(app.topic_cmd, {"cmd": "set_welcome", "text": "评委您好，欢迎检阅语音播报盒！", "play": True})
    assert app.cfg["welcome_text"] == "评委您好，欢迎检阅语音播报盒！"
    assert "评委您好" in app.last_speech
    assert storage.load_config()["welcome_text"] == "评委您好，欢迎检阅语音播报盒！"

    # 3. 按键长按切模式 + 敲击机身重播
    sensors.next_btn = "long"
    app.step()
    assert app.cfg["mode"] == "weather"
    sensors.next_tap = True
    app.step()
    assert app.tap_count == 1
    assert app.last_trigger == "tap_replay"

    # 4. 模拟断网播报缓存旧天气并声明采集时间
    mqtt.inject_cmd(app.topic_cmd, {"cmd": "simulate_offline", "enabled": True, "play": True})
    assert app.sim_offline is True
    assert app.weather_is_cached is True
    assert "当前网络离线" in app.last_speech

    # 5. 多时段播报（到岗 08:30）触发且当天去重
    app.sim_offline = False
    t_morning = tts_clock.parse_local_iso_to_utc("2026-12-05T08:30", 8)
    fired = app.check_schedules(now_ts=t_morning)
    assert fired == "morning"
    assert "早上好" in app.last_speech
    assert app.check_schedules(now_ts=t_morning) is None  # 当天不重复播

    # 6. 光敏进入暗环境自动降音量
    sensors.last_lux_v = 2.95
    app._last_light_ms = -10000
    app.step()
    assert audio.is_night_vol is True
    assert audio.speaker_vol == app.cfg["night_speaker_vol"]

    # 7. 当日节日祝福表自定义添加并生效
    mqtt.inject_cmd(app.topic_cmd, {"cmd": "set_holidays", "holidays": {"12-05": "展示日特别祝福，祝演练顺利！"}})
    hol = tts_weather.match_holiday(app.cfg["holidays"], unix_ts=t_morning, tz_offset_h=8)
    assert "展示日特别祝福" in hol

    # 8. CMS HTTPS 天气中继下发（push_weather）直接更新天气与缓存并播报
    relayed_w = {
        "city": "北京",
        "temp": 6.5,
        "temp_min": -1.0,
        "temp_max": 9.0,
        "weather_text": "晴朗",
        "wmo_code": 0,
        "wind_kmh": 8.0,
        "fetched_ts": t_morning,
        "source": "open-meteo",
    }
    mqtt.inject_cmd(app.topic_cmd, {"cmd": "push_weather", "weather": relayed_w, "play": True})
    assert app.weather["city"] == "北京" and app.weather_is_cached is False
    assert "今日北京天气晴朗" in app.last_speech
    assert storage.load_weather_cache()["city"] == "北京"


def test_cms_server_http_and_sqlite_api():
    httpd, bridge, store = create_server(
        host="127.0.0.1",
        port=0,
        db_path=":memory:",
        enable_mqtt=False,
    )
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        # 模拟收到设备状态与播报事件
        bridge._on_mqtt_message(
            "uniknect/tts_box/tts_box_01/state",
            json.dumps(
                {
                    "device_id": "tts_box_01",
                    "online": True,
                    "mqtt_online": True,
                    "mode": "combo",
                    "city": "上海",
                    "welcome_text": "欢迎打卡",
                    "indoor_temp": 25.1,
                    "indoor_humi": 52.0,
                    "rsrp": -88,
                }
            ).encode("utf-8"),
        )
        bridge._on_mqtt_message(
            "uniknect/tts_box/tts_box_01/event",
            json.dumps(
                {
                    "local_time": "2026-12-05 18:10:00",
                    "trigger": "boot",
                    "mode": "combo",
                    "spk_vol": 4,
                    "text": "欢迎打卡，今日上海天气晴朗。",
                }
            ).encode("utf-8"),
        )

        # 验证 HTML 首页
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as r:
            html = r.read().decode("utf-8")
            assert r.status == 200
            assert "TTS 天气" in html

        # 验证 /api/devices & /api/state & /api/events & /api/presets
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/devices", timeout=5) as r:
            devs = json.loads(r.read().decode("utf-8"))["devices"]
            assert len(devs) == 1 and devs[0]["device_id"] == "tts_box_01"

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state?device_id=tts_box_01", timeout=5) as r:
            st = json.loads(r.read().decode("utf-8"))
            assert st["found"] is True and st["state"]["city"] == "上海"

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/events?device_id=tts_box_01", timeout=5) as r:
            ev = json.loads(r.read().decode("utf-8"))
            assert len(ev["events"]) == 1 and "欢迎打卡" in ev["events"][0]["text"]

        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/presets", timeout=5) as r:
            pr = json.loads(r.read().decode("utf-8"))
            assert len(pr["cities"]) >= 5 and len(pr["welcomes"]) >= 3
    finally:
        httpd.shutdown()
        httpd.server_close()
        bridge.stop()
        store.close()


def test_cms_and_device_end_to_end_via_loopback_mqtt_broker():
    """真实 TCP MQTT 3.1.1 环回 Broker 端到端集成测试：HTTP POST /api/command -> MQTT -> TTSBoxApp -> MQTT -> CMS SQLite。"""
    import socket
    from mqtt_lite import MQTTLiteClient, decode_publish_body, encode_publish

    # 启动最小环回 MQTT 3.1.1 Broker（支持 CONNECT/SUBSCRIBE/PUBLISH/PINGREQ 转发）
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    broker_port = srv.getsockname()[1]
    srv.listen(8)
    srv.settimeout(0.5)

    stop_evt = threading.Event()
    clients = []
    lock = threading.Lock()

    def _recv_exact(conn, n):
        buf = bytearray()
        while len(buf) < n:
            c = conn.recv(n - len(buf))
            if not c:
                raise EOFError
            buf += c
        return bytes(buf)

    def _handle_client(conn):
        conn.settimeout(0.5)
        with lock:
            clients.append(conn)
        try:
            while not stop_evt.is_set():
                try:
                    hdr = _recv_exact(conn, 1)[0]
                except socket.timeout:
                    continue
                mult, rem = 1, 0
                while True:
                    b = _recv_exact(conn, 1)[0]
                    rem += (b & 0x7F) * mult
                    if not (b & 0x80):
                        break
                    mult *= 128
                body = _recv_exact(conn, rem) if rem > 0 else b""
                ptype = hdr >> 4
                if ptype == 1:  # CONNECT -> CONNACK
                    conn.sendall(b"\x20\x02\x00\x00")
                elif ptype == 8:  # SUBSCRIBE -> SUBACK
                    pid = body[:2]
                    conn.sendall(b"\x90\x03" + pid + b"\x00")
                elif ptype == 12:  # PINGREQ -> PINGRESP
                    conn.sendall(b"\xd0\x00")
                elif ptype == 3:  # PUBLISH -> 广播给所有其他客户端
                    topic, payload, _, _ = decode_publish_body(hdr, body)
                    pkt = encode_publish(topic, payload, qos=0)
                    with lock:
                        for peer in list(clients):
                            if peer is not conn:
                                try:
                                    peer.sendall(pkt)
                                except Exception:
                                    pass
                elif ptype == 14:  # DISCONNECT
                    break
        except Exception:
            pass
        finally:
            with lock:
                if conn in clients:
                    clients.remove(conn)
            try:
                conn.close()
            except Exception:
                pass

    def _accept_loop():
        while not stop_evt.is_set():
            try:
                c, _ = srv.accept()
                threading.Thread(target=_handle_client, args=(c,), daemon=True).start()
            except socket.timeout:
                continue
            except Exception:
                break

    threading.Thread(target=_accept_loop, daemon=True).start()

    httpd, bridge, store = create_server(
        host="127.0.0.1",
        port=0,
        db_path=":memory:",
        broker="127.0.0.1",
        mqtt_port=broker_port,
        enable_mqtt=True,
    )
    http_port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    # 适配器将 MQTTLiteClient 包装成 umqtt 接口供设备端 TTSBoxApp 使用
    dev_mqtt_raw = MQTTLiteClient("dev_e2e_01", "127.0.0.1", broker_port)
    inbox = []
    dev_mqtt_raw.on_message = lambda t, p: inbox.append((t.encode("utf-8"), p))
    dev_mqtt_raw.start_background(["uniknect/tts_box/tts_box_01/cmd"])

    class _Adapter:
        def __init__(self):
            self.cb = None
        def set_callback(self, cb):
            self.cb = cb
        def subscribe(self, topic):
            pass
        def publish(self, topic, payload):
            dev_mqtt_raw.publish(topic.decode("utf-8"), payload)
        def check_msg(self):
            while inbox:
                t, p = inbox.pop(0)
                if self.cb:
                    self.cb(t, p)

    try:
        # 等待 CMS 与设备均连上环回 Broker
        for _ in range(30):
            if bridge.mqtt_status.get("connected") and dev_mqtt_raw.connected:
                break
            time.sleep(0.1)
        assert bridge.mqtt_status.get("connected") and dev_mqtt_raw.connected

        app = TTSBoxApp(
            storage=TTSStorage(backend=MemFileBackend(has_sd=True)),
            audio=TTSAudioEngine(audio_cls=FakeAudio),
            sensors=FakeSensors(),
            net=FakeNet(connected=True),
            mqtt_client=_Adapter(),
            http_get=lambda u, **kw: FakeResp(SAMPLE_OPEN_METEO),
        )
        app.boot()
        time.sleep(0.25)

        # 通过真实 HTTP POST /api/command 远程改欢迎词
        req = urllib.request.Request(
            f"http://127.0.0.1:{http_port}/api/command",
            data=json.dumps(
                {"device_id": "tts_box_01", "payload": {"cmd": "set_welcome", "text": "端到端远程改词成功！", "play": True}}
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=5) as r:
            res = json.loads(r.read().decode("utf-8"))
            assert res["ok"] is True

        # 设备轮询收到 MQTT 指令并回传新状态
        for _ in range(20):
            app.step()
            if app.cfg["welcome_text"] == "端到端远程改词成功！":
                break
            time.sleep(0.05)
        time.sleep(0.25)

        with urllib.request.urlopen(f"http://127.0.0.1:{http_port}/api/state?device_id=tts_box_01", timeout=5) as r:
            st = json.loads(r.read().decode("utf-8"))["state"]
            assert st["welcome_text"] == "端到端远程改词成功！"
            assert st["weather"]["city"] == "上海"

        with urllib.request.urlopen(f"http://127.0.0.1:{http_port}/api/events?device_id=tts_box_01", timeout=5) as r:
            evts = json.loads(r.read().decode("utf-8"))["events"]
            assert any("端到端远程改词成功" in e["text"] for e in evts)
    finally:
        dev_mqtt_raw.stop()
        httpd.shutdown()
        httpd.server_close()
        bridge.stop()
        store.close()
        stop_evt.set()
        srv.close()
