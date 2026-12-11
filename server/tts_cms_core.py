# tts_cms_core.py - TTS 天气/签到播报盒 CMS 后端核心存储与状态管理（纯标准库 SQLite）

import json
import sqlite3
import threading
import time


CITY_PRESETS = [
    {"city": "上海", "lat": 31.2304, "lon": 121.4737},
    {"city": "北京", "lat": 39.9042, "lon": 116.4074},
    {"city": "深圳", "lat": 22.5431, "lon": 114.0579},
    {"city": "广州", "lat": 23.1291, "lon": 113.2644},
    {"city": "杭州", "lat": 30.2741, "lon": 120.1551},
    {"city": "合肥", "lat": 31.8206, "lon": 117.2272},
    {"city": "成都", "lat": 30.5728, "lon": 104.0668},
    {"city": "武汉", "lat": 30.5928, "lon": 114.3055},
    {"city": "南京", "lat": 32.0603, "lon": 118.7969},
    {"city": "西安", "lat": 34.3416, "lon": 108.9398},
]

WELCOME_PRESETS = [
    "欢迎各位评委莅临指导，UniKnect 蜂窝语音播报盒已就绪！",
    "早上好，欢迎到岗打卡！祝你今天高效顺心，好运连连。",
    "欢迎光临智能展厅，无需 WiFi，上电即享 4G 语音天气播报。",
    "午安提醒：忙碌之余记得喝杯温水，保持好心情！",
]


class TTSCMSStore:
    """持久化设备状态、播报历史事件与 CMS 下发指令审计记录。"""

    def __init__(self, db_path=":memory:"):
        self.db_path = db_path
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self):
        with self._lock:
            cur = self._conn.cursor()
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS devices (
                    device_id TEXT PRIMARY KEY,
                    updated_ts REAL NOT NULL,
                    state_json TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id TEXT NOT NULL,
                    recv_ts REAL NOT NULL,
                    trigger TEXT,
                    mode TEXT,
                    cached_weather INTEGER DEFAULT 0,
                    night_vol INTEGER DEFAULT 0,
                    spk_vol INTEGER DEFAULT 0,
                    text TEXT,
                    raw_json TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS commands (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_id TEXT NOT NULL,
                    sent_ts REAL NOT NULL,
                    cmd TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    published INTEGER DEFAULT 0
                )
                """
            )
            self._conn.commit()

    def upsert_state(self, device_id, state_dict, now_ts=None):
        ts = time.time() if now_ts is None else float(now_ts)
        raw = json.dumps(state_dict, ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO devices (device_id, updated_ts, state_json)
                VALUES (?, ?, ?)
                ON CONFLICT(device_id) DO UPDATE SET
                    updated_ts = excluded.updated_ts,
                    state_json = excluded.state_json
                """,
                (device_id, ts, raw),
            )
            self._conn.commit()

    def record_event(self, device_id, evt_dict, now_ts=None):
        ts = time.time() if now_ts is None else float(now_ts)
        raw = json.dumps(evt_dict, ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO events (device_id, recv_ts, trigger, mode, cached_weather, night_vol, spk_vol, text, raw_json)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    device_id,
                    ts,
                    str(evt_dict.get("trigger", "")),
                    str(evt_dict.get("mode", "")),
                    1 if evt_dict.get("cached_weather") else 0,
                    1 if evt_dict.get("night_vol") else 0,
                    int(evt_dict.get("spk_vol", 0) or 0),
                    str(evt_dict.get("text", "")),
                    raw,
                ),
            )
            self._conn.commit()

    def record_command(self, device_id, cmd_dict, published=True, now_ts=None):
        ts = time.time() if now_ts is None else float(now_ts)
        raw = json.dumps(cmd_dict, ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO commands (device_id, sent_ts, cmd, payload_json, published)
                VALUES (?, ?, ?, ?, ?)
                """,
                (device_id, ts, str(cmd_dict.get("cmd", "")), raw, 1 if published else 0),
            )
            self._conn.commit()

    def list_devices(self, now_ts=None, online_window_s=90.0):
        now = time.time() if now_ts is None else float(now_ts)
        with self._lock:
            rows = self._conn.execute(
                "SELECT device_id, updated_ts, state_json FROM devices ORDER BY updated_ts DESC"
            ).fetchall()
        out = []
        for r in rows:
            st = json.loads(r["state_json"])
            age = max(0.0, now - float(r["updated_ts"]))
            out.append(
                {
                    "device_id": r["device_id"],
                    "updated_ts": r["updated_ts"],
                    "age_s": round(age, 1),
                    "reachable": age <= online_window_s and bool(st.get("mqtt_online", True)),
                    "mode": st.get("mode", "combo"),
                    "city": st.get("city", ""),
                    "online": bool(st.get("online", False)),
                    "weather_cached": bool(st.get("weather_cached", False)),
                    "rsrp": st.get("rsrp"),
                }
            )
        return out

    def get_state(self, device_id, now_ts=None, online_window_s=90.0):
        now = time.time() if now_ts is None else float(now_ts)
        with self._lock:
            row = self._conn.execute(
                "SELECT updated_ts, state_json FROM devices WHERE device_id = ?",
                (device_id,),
            ).fetchone()
        if row is None:
            return None
        st = json.loads(row["state_json"])
        age = max(0.0, now - float(row["updated_ts"]))
        st["_cms_updated_ts"] = row["updated_ts"]
        st["_cms_age_s"] = round(age, 1)
        st["_cms_reachable"] = age <= online_window_s
        return st

    def list_events(self, device_id=None, limit=40):
        with self._lock:
            if device_id:
                rows = self._conn.execute(
                    "SELECT id, device_id, recv_ts, trigger, mode, cached_weather, night_vol, spk_vol, text, raw_json "
                    "FROM events WHERE device_id = ? ORDER BY id DESC LIMIT ?",
                    (device_id, int(limit)),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT id, device_id, recv_ts, trigger, mode, cached_weather, night_vol, spk_vol, text, raw_json "
                    "FROM events ORDER BY id DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
        out = []
        for r in rows:
            raw = json.loads(r["raw_json"])
            out.append(
                {
                    "id": r["id"],
                    "device_id": r["device_id"],
                    "recv_ts": r["recv_ts"],
                    "local_time": raw.get("local_time", ""),
                    "trigger": r["trigger"],
                    "mode": r["mode"],
                    "cached_weather": bool(r["cached_weather"]),
                    "night_vol": bool(r["night_vol"]),
                    "spk_vol": r["spk_vol"],
                    "text": r["text"],
                }
            )
        return out

    def list_commands(self, device_id=None, limit=25):
        with self._lock:
            if device_id:
                rows = self._conn.execute(
                    "SELECT id, device_id, sent_ts, cmd, payload_json, published "
                    "FROM commands WHERE device_id = ? ORDER BY id DESC LIMIT ?",
                    (device_id, int(limit)),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT id, device_id, sent_ts, cmd, payload_json, published "
                    "FROM commands ORDER BY id DESC LIMIT ?",
                    (int(limit),),
                ).fetchall()
        return [
            {
                "id": r["id"],
                "device_id": r["device_id"],
                "sent_ts": r["sent_ts"],
                "cmd": r["cmd"],
                "payload": json.loads(r["payload_json"]),
                "published": bool(r["published"]),
            }
            for r in rows
        ]

    def close(self):
        with self._lock:
            self._conn.close()
