# simulate_tts_box.py - 在无实体开发板时运行虚拟 TTS 播报盒（直接复用设备端 tts_box_app 状态机）

import argparse
import json
import os
import sys
import time
import urllib.request

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(ROOT, "micropython", "tts_box"))
sys.path.insert(0, os.path.join(ROOT, "server"))

from mqtt_lite import MQTTLiteClient
from tts_audio import TTSAudioEngine
from tts_box_app import TTSBoxApp
from tts_sensors import LightHysteresis, TapDetector
from tts_storage import TTSStorage


class _DiskBackend:
    def __init__(self, base_dir):
        os.makedirs(base_dir, exist_ok=True)
        self.base_dir = base_dir

    def _p(self, path):
        return os.path.join(self.base_dir, path.replace("SD:", "sd_"))

    def probe_sd(self):
        return True

    def exists(self, path):
        return os.path.exists(self._p(path))

    def file_size(self, path):
        p = self._p(path)
        return os.path.getsize(p) if os.path.exists(p) else 0

    def write_text(self, path, text):
        with open(self._p(path), "w", encoding="utf-8") as f:
            f.write(text)

    def read_text(self, path, max_bytes=16384):
        p = self._p(path)
        if not os.path.exists(p):
            return None
        with open(p, "r", encoding="utf-8") as f:
            return f.read(max_bytes)

    def append_line(self, path, text):
        with open(self._p(path), "a", encoding="utf-8") as f:
            f.write(text)

    def remove(self, path):
        p = self._p(path)
        if os.path.exists(p):
            os.remove(p)


class _SimAudio:
    TTS_END = 2
    TTS_STOP = 3

    def __init__(self):
        self._cb = None

    def init(self, cb):
        self._cb = cb
        return True

    def set_speaker_volume(self, v):
        pass

    def tts_set_volume(self, v):
        pass

    def tts_set_speed(self, v):
        pass

    def tts_play(self, text):
        print(f"  🔊 [SIM-SPEAKER] {text}")
        if self._cb:
            self._cb(self.TTS_END)

    def tts_stop(self):
        if self._cb:
            self._cb(self.TTS_STOP)

    def deinit(self):
        pass


class _SimSensors:
    def __init__(self):
        self.tap = TapDetector()
        self.light = LightHysteresis()
        self.last_temp = 24.6
        self.last_humi = 51.0
        self.last_lux_v = 1.65

    def poll_button(self):
        return None

    def poll_tap(self, enabled=True):
        return False

    def read_indoor(self):
        return self.last_temp, self.last_humi

    def read_light_voltage(self):
        return self.last_lux_v

    def poll_light(self):
        return self.last_lux_v, self.light.update(self.last_lux_v)

    def set_leds(self, **kwargs):
        pass

    def update_lcd(self, **kwargs):
        pass

    def deinit(self):
        pass


class _SimNet:
    def is_connected(self):
        return True

    def query_usim(self):
        return True

    def attach(self):
        return True

    def get_signal(self):
        return (-86, 76)


class _UrllibResp:
    def __init__(self, code, text):
        self.status_code = code
        self.text = text

    def json(self):
        return json.loads(self.text)

    def close(self):
        pass


def _urllib_get(url, timeout=10, ssl_params=None):
    with urllib.request.urlopen(url, timeout=timeout) as r:
        return _UrllibResp(r.status, r.read().decode("utf-8"))


class _MQTTAdapter:
    def __init__(self, broker, port, device_id):
        self._client = MQTTLiteClient(client_id=f"sim_{device_id}_{int(time.time())%1000}", host=broker, port=port)
        self._cb = None
        self._inbox = []
        self._client.on_message = lambda t, p: self._inbox.append((t.encode("utf-8"), p))
        self._client.connect()

    def set_callback(self, cb):
        self._cb = cb

    def subscribe(self, topic_bytes):
        topic = topic_bytes.decode("utf-8") if isinstance(topic_bytes, bytes) else topic_bytes
        self._client.start_background([topic])

    def publish(self, topic_bytes, payload_bytes):
        topic = topic_bytes.decode("utf-8") if isinstance(topic_bytes, bytes) else topic_bytes
        self._client.publish(topic, payload_bytes)

    def check_msg(self):
        while self._inbox:
            t, p = self._inbox.pop(0)
            if self._cb:
                self._cb(t, p)

    def disconnect(self):
        self._client.stop()


def main():
    parser = argparse.ArgumentParser(description="Run a virtual TTS Weather/Check-in Box connected to MQTT CMS")
    parser.add_argument("--device-id", default="tts_box_sim")
    parser.add_argument("--broker", default="broker.emqx.io")
    parser.add_argument("--port", type=int, default=1883)
    parser.add_argument("--data-dir", default="/tmp/tts_box_sim_storage")
    args = parser.parse_args()

    storage = TTSStorage(backend=_DiskBackend(args.data_dir))
    audio = TTSAudioEngine(audio_cls=_SimAudio)
    sensors = _SimSensors()
    mqtt = _MQTTAdapter(args.broker, args.port, args.device_id)

    app = TTSBoxApp(
        storage=storage,
        audio=audio,
        sensors=sensors,
        net=_SimNet(),
        mqtt_client=mqtt,
        http_get=_urllib_get,
    )
    app.device_id = args.device_id
    app.cfg["device_id"] = args.device_id
    app.topic_cmd = f"uniknect/tts_box/{args.device_id}/cmd"
    app.topic_state = f"uniknect/tts_box/{args.device_id}/state"
    app.topic_event = f"uniknect/tts_box/{args.device_id}/event"
    app.run()


if __name__ == "__main__":
    main()
