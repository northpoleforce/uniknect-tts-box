# tts_box_app.py - TTS 天气/签到播报盒主控状态机（UniKnect Gen1 Pro / EC200U）

import gc
import json
import time

import tts_clock
import tts_config
import tts_weather
from tts_audio import TTSAudioEngine
from tts_sensors import BoxSensors
from tts_storage import TTSStorage


def _ticks_ms():
    if hasattr(time, "ticks_ms"):
        return time.ticks_ms()
    return int(time.monotonic() * 1000)


def _ticks_diff(a, b):
    if hasattr(time, "ticks_diff"):
        return time.ticks_diff(a, b)
    return a - b


def _merge_config(base_cfg, saved_cfg):
    cfg = dict(base_cfg)
    if not isinstance(saved_cfg, dict):
        return cfg
    for k, v in saved_cfg.items():
        if k in cfg:
            cfg[k] = v
    return cfg


class TTSBoxApp:
    """
    TTS 天气/签到播报盒核心控制器：
    - 上电联网校时 -> 拉取实时天气（自动存 SD/UFS 缓存，断网读缓存并声明采集时间）；
    - 上电自动播报（天气 / 签到 / 综合模式）；
    - 按键短按重播、长按切换模式（天气 <-> 签到 <-> 综合）；
    - LIS2DH12 敲击机身重播；
    - GL5528 光敏暗环境自动降音量（带滞回防抖）；
    - AHT20 室内温湿度融合播报；
    - 多时段自动播报（到岗/午饭/下班）+ 当日节日祝福表；
    - MQTT 远程 CMS 改欢迎词、切模式、插播、调音量、更新城市与时段、上报实时遥测。
    """

    MODES = ("weather", "checkin", "combo")
    MODE_LABELS = {
        "weather": "天气模式",
        "checkin": "签到模式",
        "combo": "综合播报模式",
    }

    def __init__(
        self,
        storage=None,
        audio=None,
        sensors=None,
        net=None,
        mqtt_client=None,
        http_get=None,
        enable_lcd=None,
        enable_gnss=None,
    ):
        self.storage = storage if storage is not None else TTSStorage()
        saved = self.storage.load_config()
        self.cfg = _merge_config(tts_config.default_runtime_config(), saved)

        self.audio = audio if audio is not None else TTSAudioEngine()
        lcd_on = tts_config.ENABLE_LCD if enable_lcd is None else enable_lcd
        self.enable_gnss = tts_config.ENABLE_GNSS if enable_gnss is None else enable_gnss
        self.sensors = sensors if sensors is not None else BoxSensors(
            enable_lcd=lcd_on,
            tap_threshold=self.cfg.get("tap_threshold", 2.8),
            tap_cooldown_ms=self.cfg.get("tap_cooldown_ms", 2500),
            dark_v_on=self.cfg.get("dark_v_on", 2.45),
            dark_v_off=self.cfg.get("dark_v_off", 2.15),
            high_is_dark=self.cfg.get("ldr_high_is_dark", True),
        )

        self._net = net
        self._mqtt = mqtt_client
        self._http_get = http_get
        self._external_mqtt = mqtt_client is not None

        self.device_id = self.cfg.get("device_id", tts_config.DEVICE_ID)
        prefix = tts_config.MQTT_TOPIC_PREFIX
        self.topic_cmd = "%s/%s/cmd" % (prefix, self.device_id)
        self.topic_state = "%s/%s/state" % (prefix, self.device_id)
        self.topic_event = "%s/%s/event" % (prefix, self.device_id)

        self.net_online = False
        self.mqtt_online = False
        self.clock_synced = False
        self.sim_offline = False

        self.weather = self.storage.load_weather_cache()
        self.weather_is_cached = self.weather is not None
        self.last_weather_err = ""
        self.last_weather_fetch_ms = -10000000

        self.last_speech = ""
        self.last_trigger = "boot"
        self.checkin_count = 0
        self.tap_count = 0
        self.rsrp = None
        self.sinr_db = None

        self._fired_slots = {}  # {slot_id: "YYYY-MM-DD"}
        self._last_light_ms = 0
        self._last_sched_ms = 0
        self._last_hb_ms = 0
        self._last_mqtt_retry_ms = 0
        self._running = False

    # -------------------- 硬件与网络初始化 --------------------

    def _init_network(self):
        if self.sim_offline:
            self.net_online = False
            return False
        if self._net is None:
            try:
                from quectel import Log, Network
                try:
                    Log().set_level(Log.NONE)
                except Exception:
                    pass
                self._net = Network()
                self._net.init()
            except Exception as e:
                print("[NET] init err:", e)
                self.net_online = False
                return False
        try:
            if not self._net.is_connected():
                if self._net.query_usim():
                    self._net.attach()
            self.net_online = bool(self._net.is_connected())
        except Exception as e:
            print("[NET] attach err:", e)
            self.net_online = False
        self._refresh_signal()
        return self.net_online

    def _refresh_signal(self):
        if self._net is None or not self.net_online:
            return
        try:
            if hasattr(self._net, "get_signal"):
                sig = self._net.get_signal()
                if isinstance(sig, (tuple, list)) and len(sig) >= 2:
                    self.rsrp = sig[0]
                    sinr_raw = sig[1]
                    if sinr_raw is not None and sinr_raw != 255:
                        self.sinr_db = round(sinr_raw / 2.0 - 23.5, 1)
        except Exception:
            pass

    def _try_gnss_location(self):
        if not self.enable_gnss:
            return False
        try:
            from quectel import GNSS
            gnss = GNSS()
            if gnss.start():
                loc = None
                for _ in range(5):
                    loc = gnss.get_location()
                    if loc and loc.get("latitude") and loc.get("longitude"):
                        break
                    time.sleep(1)
                gnss.stop()
                if loc and loc.get("latitude") and loc.get("longitude"):
                    self.cfg["lat"] = round(float(loc["latitude"]), 4)
                    self.cfg["lon"] = round(float(loc["longitude"]), 4)
                    self.cfg["city"] = "本地"
                    self.storage.save_config(self.cfg)
                    print("[GNSS] updated coords:", self.cfg["lat"], self.cfg["lon"])
                    return True
        except Exception as e:
            print("[GNSS] skip:", e)
        return False

    def _connect_mqtt(self):
        if self.sim_offline or not self.net_online:
            self.mqtt_online = False
            return False
        if self._external_mqtt:
            try:
                self._mqtt.set_callback(self._on_mqtt_msg)
                self._mqtt.subscribe(self.topic_cmd.encode("utf-8"))
                self.mqtt_online = True
                return True
            except Exception as e:
                print("[MQTT] ext subscribe err:", e)
                self.mqtt_online = False
                return False

        try:
            from umqtt.robust import MQTTClient
            cid = "%s_%d" % (self.device_id, _ticks_ms() & 0xFFFF)
            client = MQTTClient(
                client_id=cid,
                server=tts_config.MQTT_BROKER,
                port=tts_config.MQTT_PORT,
                user=tts_config.MQTT_USER,
                password=tts_config.MQTT_PASS,
                keepalive=tts_config.MQTT_KEEPALIVE,
            )
            client.set_callback(self._on_mqtt_msg)
            client.connect(clean_session=True)
            client.subscribe(self.topic_cmd.encode("utf-8"))
            self._mqtt = client
            self.mqtt_online = True
            print("[MQTT] connected & subscribed:", self.topic_cmd)
            return True
        except Exception as e:
            print("[MQTT] connect err:", e)
            self.mqtt_online = False
            return False

    def _sync_clock(self):
        if self.sim_offline or not self.net_online:
            return False
        ok, src, iso = tts_clock.sync_clock_via_http()
        if ok:
            self.clock_synced = True
            print("[CLK] synced via", src, "->", iso)
        return ok

    # -------------------- 天气拉取与离线缓存 --------------------

    def refresh_weather(self):
        """在线拉取 Open-Meteo 天气并刷新 SD/UFS 缓存；离线或失败时自动回退本地缓存。"""
        self.last_weather_fetch_ms = _ticks_ms()
        if self.sim_offline or not self.net_online:
            self.last_weather_err = "offline"
            if self.weather is None:
                self.weather = self.storage.load_weather_cache()
            self.weather_is_cached = True
            return False

        w, err = tts_weather.fetch_weather(
            lat=self.cfg.get("lat", 31.2304),
            lon=self.cfg.get("lon", 121.4737),
            city=self.cfg.get("city", "上海"),
            tz_offset_h=self.cfg.get("tz_offset_h", 8),
            http_get=self._http_get,
        )
        if w is not None:
            self.weather = w
            self.weather_is_cached = False
            self.last_weather_err = ""
            self.storage.save_weather_cache(w)
            print("[WEATHER] live:", w["city"], w["weather_text"], w["temp"], "C")
            return True

        self.last_weather_err = err
        print("[WEATHER] fetch failed, using cache:", err)
        if self.weather is None:
            self.weather = self.storage.load_weather_cache()
        self.weather_is_cached = True
        return False

    # -------------------- 播报合成与触发 --------------------

    def _apply_ambient_volume(self):
        v, is_dark = self.sensors.poll_light()
        changed = self.audio.apply_light_profile(is_dark, self.cfg)
        return v, is_dark, changed

    def build_speech(self, mode=None, slot=None, user_name=""):
        m = mode or self.cfg.get("mode", "combo")
        tz = self.cfg.get("tz_offset_h", 8)
        in_t, in_h = self.sensors.read_indoor()
        holiday = tts_weather.match_holiday(self.cfg.get("holidays"), tz_offset_h=tz)
        welcome = self.cfg.get("welcome_text", "")

        if slot is not None:
            return tts_weather.compose_checkin_speech(
                welcome_text=welcome,
                slot=slot,
                holiday_text=holiday,
                indoor_temp=in_t if slot.get("include_indoor", True) else None,
                indoor_humi=in_h if slot.get("include_indoor", True) else None,
                weather=self.weather,
                is_cached=self.weather_is_cached,
                include_weather=bool(slot.get("include_weather", False)),
                tz_offset_h=tz,
                user_name=user_name,
            )

        if m == "weather":
            return tts_weather.compose_weather_speech(
                self.weather,
                indoor_temp=in_t,
                indoor_humi=in_h,
                is_cached=self.weather_is_cached,
                tz_offset_h=tz,
            )
        if m == "checkin":
            return tts_weather.compose_checkin_speech(
                welcome_text=welcome,
                slot=None,
                holiday_text=holiday,
                indoor_temp=in_t,
                indoor_humi=in_h,
                weather=self.weather,
                is_cached=self.weather_is_cached,
                include_weather=False,
                tz_offset_h=tz,
                user_name=user_name,
            )
        # combo
        return tts_weather.compose_combo_speech(
            welcome_text=welcome,
            weather=self.weather,
            indoor_temp=in_t,
            indoor_humi=in_h,
            holiday_text=holiday,
            is_cached=self.weather_is_cached,
            tz_offset_h=tz,
        )

    def broadcast(self, text=None, mode=None, slot=None, trigger="manual", user_name="", interrupt=True):
        """应用光敏昼夜音量、播报中文语音、写 SD/UFS 历史并向云端上报事件。"""
        self._apply_ambient_volume()
        speech = text if text is not None else self.build_speech(mode=mode, slot=slot, user_name=user_name)
        ok, n_chunks = self.audio.speak(speech, interrupt=interrupt)
        self.last_speech = speech
        self.last_trigger = trigger

        now_ts = tts_clock.unix_now()
        tz = self.cfg.get("tz_offset_h", 8)
        entry = {
            "ts": now_ts,
            "local_time": tts_clock.format_local_iso(now_ts, tz),
            "trigger": trigger,
            "mode": mode or self.cfg.get("mode", "combo"),
            "cached_weather": self.weather_is_cached,
            "night_vol": self.audio.is_night_vol,
            "spk_vol": self.audio.speaker_vol,
            "text": speech,
        }
        self.storage.append_history(entry)
        self._publish_json(self.topic_event, entry)
        self._sync_indicators()
        print("[TTS][%s] (%d segs, vol=%d/%d) %s" % (trigger, n_chunks, self.audio.speaker_vol, self.audio.tts_vol, speech))
        return ok, speech

    def cycle_mode(self, play=True):
        cur = self.cfg.get("mode", "combo")
        idx = self.MODES.index(cur) if cur in self.MODES else 0
        nxt = self.MODES[(idx + 1) % len(self.MODES)]
        self.cfg["mode"] = nxt
        self.storage.save_config(self.cfg)
        label = self.MODE_LABELS.get(nxt, nxt)
        if play:
            prefix = "已切换为%s。" % label
            body = self.build_speech(mode=nxt)
            self.broadcast(text=prefix + body, mode=nxt, trigger="mode_switch")
        self.publish_state()
        return nxt

    # -------------------- 多时段自动播报 --------------------

    def check_schedules(self, now_ts=None):
        ts = tts_clock.unix_now() if now_ts is None else now_ts
        if not tts_clock.is_clock_valid(ts):
            return None
        tz = self.cfg.get("tz_offset_h", 8)
        y, m, d, hh, mm, _ = tts_clock.unix_to_tuple(ts, tz)
        today_key = "%04d-%02d-%02d" % (y, m, d)

        for slot in self.cfg.get("schedules", []):
            if not slot.get("enabled", True):
                continue
            sid = slot.get("id") or slot.get("label") or "slot"
            if self._fired_slots.get(sid) == today_key:
                continue
            if int(slot.get("hour", -1)) == hh and int(slot.get("minute", -1)) == mm:
                self._fired_slots[sid] = today_key
                if slot.get("include_weather") and self.net_online and not self.sim_offline:
                    self.refresh_weather()
                self.broadcast(slot=slot, trigger="schedule:" + sid)
                self.publish_state()
                return sid
        return None

    # -------------------- MQTT 远程 CMS 命令处理 --------------------

    def _on_mqtt_msg(self, topic, msg):
        try:
            raw = msg.decode("utf-8") if isinstance(msg, (bytes, bytearray)) else str(msg)
            data = json.loads(raw)
        except Exception as e:
            print("[CMD] bad json:", e)
            return
        if isinstance(data, dict):
            self.handle_command(data)

    def handle_command(self, data):
        """统一处理来自 MQTT CMS 的远程控制命令，返回响应 dict。"""
        cmd = str(data.get("cmd", "")).strip().lower()
        res = {"ok": True, "cmd": cmd}

        if cmd == "set_welcome":
            text = str(data.get("text", "")).strip()
            if text:
                self.cfg["welcome_text"] = text
                self.storage.save_config(self.cfg)
                if data.get("play", True):
                    self.broadcast(text=text, mode="checkin", trigger="cms_welcome")
                res["welcome_text"] = text
            else:
                res["ok"] = False
                res["error"] = "empty text"

        elif cmd == "speak":
            text = str(data.get("text", "")).strip()
            if text:
                self.broadcast(text=text, trigger="cms_speak")
                res["text"] = text
            else:
                res["ok"] = False
                res["error"] = "empty text"

        elif cmd == "replay":
            mode = data.get("mode")
            if mode in self.MODES:
                self.broadcast(mode=mode, trigger="cms_replay")
            else:
                self.broadcast(trigger="cms_replay")

        elif cmd == "set_mode":
            mode = str(data.get("mode", "")).strip().lower()
            if mode in self.MODES:
                self.cfg["mode"] = mode
                self.storage.save_config(self.cfg)
                if data.get("play", True):
                    label = self.MODE_LABELS.get(mode, mode)
                    self.broadcast(text="已切换为%s。%s" % (label, self.build_speech(mode=mode)), mode=mode, trigger="cms_mode")
                res["mode"] = mode
            else:
                res["ok"] = False
                res["error"] = "invalid mode"

        elif cmd == "set_location":
            if "city" in data:
                self.cfg["city"] = str(data["city"]).strip() or self.cfg["city"]
            if "lat" in data and "lon" in data:
                self.cfg["lat"] = round(float(data["lat"]), 4)
                self.cfg["lon"] = round(float(data["lon"]), 4)
            self.storage.save_config(self.cfg)
            live_ok = True
            if data.get("refresh", True):
                live_ok = self.refresh_weather()
            if not live_ok and self.mqtt_online:
                self._request_weather_relay(play=bool(data.get("play", True)))
            elif data.get("play", True):
                self.broadcast(mode="weather", trigger="cms_location")
            res["city"] = self.cfg["city"]
            res["live"] = live_ok

        elif cmd == "refresh_weather":
            ok = self.refresh_weather()
            res["live"] = ok
            if not ok and self.mqtt_online:
                self._request_weather_relay(play=bool(data.get("play", False)))
            elif data.get("play", False):
                self.broadcast(mode="weather", trigger="cms_refresh")

        elif cmd == "push_weather":
            w = data.get("weather")
            if isinstance(w, dict) and w.get("temp") is not None:
                self.weather = w
                self.weather_is_cached = False
                self.last_weather_err = ""
                if w.get("city"):
                    self.cfg["city"] = str(w["city"])
                self.storage.save_weather_cache(w)
                res["city"] = w.get("city", self.cfg.get("city"))
                res["temp"] = w.get("temp")
                if data.get("play", False):
                    self.broadcast(mode=data.get("mode") or "weather", trigger="cms_weather_push")
            else:
                res["ok"] = False
                res["error"] = "invalid weather payload"

        elif cmd == "set_audio":
            for k in ("day_speaker_vol", "day_tts_vol", "night_speaker_vol", "night_tts_vol", "tts_speed"):
                if k in data:
                    self.cfg[k] = int(data[k])
            for k in ("auto_night_dim", "ldr_high_is_dark", "tap_enabled"):
                if k in data:
                    self.cfg[k] = bool(data[k])
            for k in ("dark_v_on", "dark_v_off", "tap_threshold"):
                if k in data:
                    self.cfg[k] = float(data[k])
            self.sensors.light.configure(
                self.cfg["dark_v_on"],
                self.cfg["dark_v_off"],
                self.cfg["ldr_high_is_dark"],
            )
            self.sensors.tap.threshold = self.cfg["tap_threshold"]
            self.storage.save_config(self.cfg)
            self._apply_ambient_volume()
            if data.get("test_play", False):
                self.broadcast(text="音量设置已更新，当前喇叭音量%d级。" % self.audio.speaker_vol, trigger="cms_audio_test")

        elif cmd == "set_schedules":
            scheds = data.get("schedules")
            if isinstance(scheds, list):
                self.cfg["schedules"] = scheds
                self.storage.save_config(self.cfg)
                res["count"] = len(scheds)
            else:
                res["ok"] = False
                res["error"] = "schedules must be list"

        elif cmd == "trigger_slot":
            sid = str(data.get("slot_id", "")).strip()
            found = None
            for s in self.cfg.get("schedules", []):
                if s.get("id") == sid:
                    found = s
                    break
            if found is not None:
                self.broadcast(slot=found, trigger="cms_slot:" + sid)
                res["slot_id"] = sid
            else:
                res["ok"] = False
                res["error"] = "slot not found"

        elif cmd == "set_holidays":
            hols = data.get("holidays")
            if isinstance(hols, dict):
                self.cfg["holidays"] = hols
                self.storage.save_config(self.cfg)
                res["count"] = len(hols)
            else:
                res["ok"] = False
                res["error"] = "holidays must be dict"

        elif cmd == "checkin":
            self.checkin_count += 1
            user = str(data.get("user", "")).strip()
            self.broadcast(mode="checkin", user_name=user, trigger="cms_checkin")
            res["checkin_count"] = self.checkin_count

        elif cmd == "simulate_offline":
            self.sim_offline = bool(data.get("enabled", False))
            if self.sim_offline:
                self.weather_is_cached = True
                if data.get("play", True):
                    self.broadcast(mode="weather", trigger="sim_offline")
            else:
                self._init_network()
                self.refresh_weather()
                if data.get("play", False):
                    self.broadcast(mode="weather", trigger="sim_online")
            res["sim_offline"] = self.sim_offline

        elif cmd == "sync_time":
            ts = data.get("ts")
            if ts is not None:
                tts_clock.set_rtc_unix(int(ts))
                self.clock_synced = True
                res["ts"] = int(ts)

        elif cmd == "stop":
            self.audio.stop()

        elif cmd == "selftest_mic":
            ok, msg = self.audio.mic_echo_selftest()
            res["ok"] = ok
            res["detail"] = msg

        elif cmd == "status":
            pass

        else:
            res["ok"] = False
            res["error"] = "unknown cmd: " + cmd

        self.publish_state(ack=res)
        return res

    # -------------------- 状态遥测与指示灯 --------------------

    def build_state_payload(self, ack=None):
        in_t, in_h = self.sensors.read_indoor()
        lux_v = self.sensors.read_light_voltage()
        now_ts = tts_clock.unix_now()
        tz = self.cfg.get("tz_offset_h", 8)
        payload = {
            "device_id": self.device_id,
            "ts": now_ts,
            "local_time": tts_clock.format_local_iso(now_ts, tz),
            "clock_synced": self.clock_synced,
            "online": self.net_online and not self.sim_offline,
            "sim_offline": self.sim_offline,
            "mqtt_online": self.mqtt_online,
            "rsrp": self.rsrp,
            "sinr_db": self.sinr_db,
            "mode": self.cfg.get("mode", "combo"),
            "welcome_text": self.cfg.get("welcome_text", ""),
            "city": self.cfg.get("city", "上海"),
            "lat": self.cfg.get("lat"),
            "lon": self.cfg.get("lon"),
            "weather": self.weather,
            "weather_cached": self.weather_is_cached,
            "weather_err": self.last_weather_err,
            "indoor_temp": in_t,
            "indoor_humi": in_h,
            "lux_v": lux_v,
            "is_dark": self.sensors.light.is_dark,
            "audio": {
                "ready": self.audio.ready,
                "speaking": self.audio.is_speaking,
                "speaker_vol": self.audio.speaker_vol,
                "tts_vol": self.audio.tts_vol,
                "tts_speed": self.audio.tts_speed,
                "night_vol": self.audio.is_night_vol,
                "auto_night_dim": self.cfg.get("auto_night_dim", True),
                "day_speaker_vol": self.cfg.get("day_speaker_vol", 4),
                "day_tts_vol": self.cfg.get("day_tts_vol", 80),
                "night_speaker_vol": self.cfg.get("night_speaker_vol", 2),
                "night_tts_vol": self.cfg.get("night_tts_vol", 40),
                "dark_v_on": self.cfg.get("dark_v_on", 2.45),
                "dark_v_off": self.cfg.get("dark_v_off", 2.15),
                "play_count": self.audio.play_count,
            },
            "tap_enabled": self.cfg.get("tap_enabled", True),
            "tap_threshold": self.cfg.get("tap_threshold", 2.8),
            "tap_count": self.tap_count,
            "checkin_count": self.checkin_count,
            "last_speech": self.last_speech,
            "last_trigger": self.last_trigger,
            "today_holiday": tts_weather.match_holiday(self.cfg.get("holidays"), now_ts, tz),
            "schedules": self.cfg.get("schedules", []),
            "holidays": self.cfg.get("holidays", {}),
            "storage": self.storage.summary(),
        }
        if ack is not None:
            payload["ack"] = ack
        return payload

    def _publish_json(self, topic, obj):
        if not self.mqtt_online or self._mqtt is None:
            return False
        try:
            body = json.dumps(obj).encode("utf-8")
            self._mqtt.publish(topic.encode("utf-8"), body)
            return True
        except Exception as e:
            print("[MQTT] publish err:", e)
            self.mqtt_online = False
            return False

    def publish_state(self, ack=None):
        return self._publish_json(self.topic_state, self.build_state_payload(ack=ack))

    def _sync_indicators(self):
        online_eff = self.net_online and not self.sim_offline
        self.sensors.set_leds(
            online=online_eff,
            speaking=self.audio.is_speaking,
            offline_or_cached=(not online_eff) or self.weather_is_cached,
        )
        out_t = self.weather.get("temp") if self.weather else None
        self.sensors.update_lcd(
            mode=self.cfg.get("mode", "combo"),
            city=self.cfg.get("city", ""),
            out_temp=out_t,
            in_temp=self.sensors.last_temp,
            in_humi=self.sensors.last_humi,
            online=online_eff,
            cached=self.weather_is_cached,
            is_dark=self.sensors.light.is_dark,
            spk_vol=self.audio.speaker_vol,
        )

    # -------------------- 生命周期与主循环 --------------------

    def _request_weather_relay(self, play=False):
        """当海外直连蜂窝链路受运营商波动阻断时，向 CMS 发起 HTTPS 天气中继请求。"""
        self._publish_json(
            self.topic_event,
            {
                "type": "weather_req",
                "device_id": self.device_id,
                "city": self.cfg.get("city", "上海"),
                "lat": self.cfg.get("lat", 31.2304),
                "lon": self.cfg.get("lon", 121.4737),
                "play": bool(play),
                "trigger": "weather_req",
                "text": "请求 CMS HTTPS 中继刷新 %s 天气" % self.cfg.get("city", "上海"),
            },
        )

    def boot(self):
        print("=== UniKnect TTS Weather & Check-in Box ===")
        print("[STORAGE] media=%s" % self.storage.media_name)
        audio_ok = self.audio.init()
        print("[AUDIO] ready=%s" % audio_ok)
        self._apply_ambient_volume()
        self.sensors.read_indoor()

        self._init_network()
        if self.net_online:
            self._sync_clock()
            time.sleep(0.35)
            gc.collect()
            self._try_gnss_location()
            live_ok = self.refresh_weather()
            self._connect_mqtt()
            if not live_ok and self.mqtt_online:
                self._request_weather_relay(play=False)
        else:
            print("[NET] offline boot -> using cached weather & welcome")
            self.weather_is_cached = True

        self._sync_indicators()
        if self.cfg.get("boot_autoplay", True):
            self.broadcast(trigger="boot")
        self.publish_state()
        gc.collect()

    def step(self):
        """单步非阻塞调度（便于主循环和单元测试复用）。"""
        now = _ticks_ms()

        # 1. 推进 TTS 多句播报队列
        self.audio.poll()

        # 2. 按键检测（短按重播 / 长按切模式）
        btn = self.sensors.poll_button()
        if btn == "short":
            if self.cfg.get("mode") == "checkin":
                self.checkin_count += 1
            self.broadcast(trigger="button_replay")
            self.publish_state()
        elif btn == "long":
            self.cycle_mode(play=True)

        # 3. LIS2DH12 敲击机身重播
        if self.sensors.poll_tap(enabled=self.cfg.get("tap_enabled", True)):
            self.tap_count += 1
            if self.cfg.get("mode") == "checkin":
                self.checkin_count += 1
            print("[TAP] knock detected (#%d) -> replay" % self.tap_count)
            self.broadcast(trigger="tap_replay")
            self.publish_state()

        # 4. MQTT 非阻塞收包与断线重连
        if self.mqtt_online and self._mqtt is not None:
            try:
                self._mqtt.check_msg()
            except Exception as e:
                print("[MQTT] check_msg err:", e)
                self.mqtt_online = False
        elif not self.sim_offline and _ticks_diff(now, self._last_mqtt_retry_ms) >= 10000:
            self._last_mqtt_retry_ms = now
            if self._init_network():
                self._connect_mqtt()

        # 5. GL5528 光敏电阻昼夜降音轮询
        if _ticks_diff(now, self._last_light_ms) >= tts_config.LIGHT_POLL_MS:
            self._last_light_ms = now
            _, is_dark, changed = self._apply_ambient_volume()
            if changed:
                print("[LIGHT] mode=%s vol=%d/%d" % ("NIGHT" if is_dark else "DAY", self.audio.speaker_vol, self.audio.tts_vol))
                self.publish_state()
            self._sync_indicators()

        # 6. 多时段自动播报（到岗/午饭/下班）
        if _ticks_diff(now, self._last_sched_ms) >= tts_config.SCHEDULE_POLL_MS:
            self._last_sched_ms = now
            self.check_schedules()

        # 7. 定时刷新天气
        if not self.sim_offline and _ticks_diff(now, self.last_weather_fetch_ms) >= tts_config.WEATHER_REFRESH_S * 1000:
            if self._init_network():
                self.refresh_weather()

        # 8. 心跳遥测与内存回收
        if _ticks_diff(now, self._last_hb_ms) >= tts_config.HEARTBEAT_S * 1000:
            self._last_hb_ms = now
            self._refresh_signal()
            self.publish_state()
            gc.collect()

    def run(self, max_steps=None):
        self.boot()
        self._running = True
        steps = 0
        try:
            while self._running:
                self.step()
                steps += 1
                if max_steps is not None and steps >= max_steps:
                    break
                time.sleep(tts_config.MAIN_TICK_MS / 1000.0)
        except KeyboardInterrupt:
            print("[APP] Interrupted by user")
        finally:
            self.deinit()

    def deinit(self):
        self._running = False
        if self._mqtt is not None and not self._external_mqtt:
            try:
                self._mqtt.disconnect()
            except Exception:
                pass
        self.audio.deinit()
        self.sensors.deinit()
        print("[APP] Stopped cleanly")
