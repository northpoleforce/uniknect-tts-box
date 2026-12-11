# tts_storage.py - SD/UFS 自适应持久化存储（天气离线缓存 + 欢迎词/时段配置 + 播报日志）

import json
import os


class _LocalFlashBackend:
    """兜底适配 STM32 本地 /flash 文件系统（当无 SD 卡且 EC200U UFS 剩余空间不足时自动启用）。"""

    def __init__(self, root="/flash"):
        self._root = root

    def _p(self, path):
        name = path[3:] if path.startswith("SD:") else path
        return self._root + "/" + name

    def probe_sd(self):
        return False

    def exists(self, path):
        try:
            os.stat(self._p(path))
            return True
        except Exception:
            return False

    def file_size(self, path):
        try:
            return os.stat(self._p(path))[6]
        except Exception:
            return 0

    def write_text(self, path, text):
        data = text.encode("utf-8") if isinstance(text, str) else text
        with open(self._p(path), "wb") as f:
            f.write(data)
        try:
            os.sync()
        except Exception:
            pass

    def read_text(self, path, max_bytes=16384):
        try:
            with open(self._p(path), "rb") as f:
                raw = f.read(max_bytes)
            return raw.decode("utf-8")
        except Exception:
            return None

    def append_line(self, path, text):
        data = text.encode("utf-8") if isinstance(text, str) else text
        with open(self._p(path), "ab") as f:
            f.write(data)
        try:
            os.sync()
        except Exception:
            pass

    def remove(self, path):
        try:
            os.remove(self._p(path))
        except Exception:
            pass


class _QuectelFileBackend:
    """适配 quectel.File（支持 SD: 与 UFS 模组侧文件系统）。"""

    def __init__(self, FileCls):
        self._File = FileCls

    def probe_sd(self):
        try:
            list(self._File.listdir("SD:*"))
            return True
        except Exception:
            try:
                f = self._File.open("SD:_tts_probe.tmp", "w")
                f.write(b"1")
                f.close()
                self._File.remove("SD:_tts_probe.tmp")
                return True
            except Exception:
                return False

    def ufs_free_bytes(self):
        try:
            st = self._File.statvfs("UFS")
            if isinstance(st, tuple) and len(st) >= 2:
                return int(st[1])
        except Exception:
            pass
        return -1

    def exists(self, path):
        # 实机验证: EC200U 上 File.listdir('*') 可能返回空列表，直接 open('r') 判断最可靠
        try:
            f = self._File.open(path, "r")
            f.close()
            return True
        except Exception:
            return False

    def file_size(self, path):
        try:
            f = self._File.open(path, "r")
            try:
                f.seek(0, self._File.SEEK_END)
                sz = f.tell()
                return sz if sz >= 0 else 0
            finally:
                f.close()
        except Exception:
            return 0

    def write_text(self, path, text):
        data = text.encode("utf-8") if isinstance(text, str) else text
        # 先删除旧文件确保覆写后不残留尾部旧字节
        self.remove(path)
        f = self._File.open(path, "w")
        try:
            f.write(data)
        finally:
            f.close()

    def read_text(self, path, max_bytes=16384):
        try:
            f = self._File.open(path, "r")
        except Exception:
            return None
        try:
            # 实机避坑: EC200U AT+QFREAD 在 EOF 处再次 read 可能阻塞；先 seek/tell 获取精确大小，绝不在 EOF 多读
            f.seek(0, self._File.SEEK_END)
            size = f.tell()
            if size <= 0:
                return ""
            target = min(size, max_bytes)
            f.seek(0, self._File.SEEK_SET)
            chunks = []
            total = 0
            while total < target:
                want = min(512, target - total)
                chunk = f.read(want)
                if not chunk:
                    break
                chunks.append(chunk)
                total += len(chunk)
                if len(chunk) < want:
                    break
            return b"".join(chunks).decode("utf-8")
        finally:
            f.close()

    def append_line(self, path, text):
        data = text.encode("utf-8") if isinstance(text, str) else text
        f = self._File.open(path, "a")
        try:
            # 实机避坑: EC200U ql_fopen('a') 指针默认在 0，必须 seek 到文件尾
            f.seek(0, self._File.SEEK_END)
            f.write(data)
        finally:
            f.close()

    def remove(self, path):
        try:
            if self.exists(path):
                self._File.remove(path)
        except Exception:
            pass


class TTSStorage:
    """
    TTS 播报盒持久化层：
    - 优先使用 `SD:` TF 卡，无卡自动降级 EC200U `UFS:`；
    - 持久化三类文件：
      1) `tts_cfg.json`：远程 CMS 改写的欢迎词、模式、城市、多时段、节日表、音量参数；
      2) `tts_weather.json`：最近一次成功拉取的天气与采集时间戳（断网播旧闻并声明时间）；
      3) `tts_hist.jsonl`：播报与签到历史日志（超限自动轮转）。
    """

    def __init__(self, backend=None, max_hist_bytes=32768, min_ufs_free=16384):
        self._media = "UFS"
        if backend is None:
            from quectel import File
            q_backend = _QuectelFileBackend(File)
            self.use_sd = q_backend.probe_sd()
            if self.use_sd:
                self._b = q_backend
                self._media = "SD"
            else:
                ufs_free = q_backend.ufs_free_bytes()
                if ufs_free >= 0 and ufs_free < min_ufs_free:
                    # 实机保护: 若 EC200U UFS 剩余空间不足（例如被历史项目日志占满），自动降级至 STM32 /flash
                    print("[STORAGE] UFS free=%dB < %dB, fallback to /flash" % (ufs_free, min_ufs_free))
                    self._b = _LocalFlashBackend("/flash")
                    self._media = "FLASH"
                    max_hist_bytes = min(max_hist_bytes, 8192)
                else:
                    self._b = q_backend
                    self._media = "UFS"
        else:
            self._b = backend
            self.use_sd = self._b.probe_sd()
            self._media = "SD" if self.use_sd else "UFS"
        self.prefix = "SD:" if self.use_sd else ""
        self.max_hist_bytes = max_hist_bytes
        self.cfg_path = self.prefix + "tts_cfg.json"
        self.weather_path = self.prefix + "tts_weather.json"
        self.hist_path = self.prefix + "tts_hist.jsonl"

    @property
    def media_name(self):
        return self._media

    def save_config(self, cfg):
        try:
            self._b.write_text(self.cfg_path, json.dumps(cfg))
            return True
        except Exception as e:
            print("[STORAGE] save_config err:", e)
            return False

    def load_config(self):
        try:
            raw = self._b.read_text(self.cfg_path)
            if not raw:
                return None
            obj = json.loads(raw)
            return obj if isinstance(obj, dict) else None
        except Exception as e:
            print("[STORAGE] load_config err:", e)
            return None

    def save_weather_cache(self, weather_dict):
        try:
            self._b.write_text(self.weather_path, json.dumps(weather_dict))
            return True
        except Exception as e:
            print("[STORAGE] save_weather err:", e)
            return False

    def load_weather_cache(self):
        try:
            raw = self._b.read_text(self.weather_path)
            if not raw:
                return None
            obj = json.loads(raw)
            return obj if isinstance(obj, dict) else None
        except Exception as e:
            print("[STORAGE] load_weather err:", e)
            return None

    def append_history(self, entry_dict):
        try:
            line = json.dumps(entry_dict) + "\n"
            if self._b.file_size(self.hist_path) + len(line) > self.max_hist_bytes:
                self._b.remove(self.hist_path)
            self._b.append_line(self.hist_path, line)
            return True
        except Exception as e:
            print("[STORAGE] append_history err:", e)
            return False

    def read_recent_history(self, limit=10):
        try:
            raw = self._b.read_text(self.hist_path, max_bytes=self.max_hist_bytes)
            if not raw:
                return []
            lines = [ln for ln in raw.split("\n") if ln.strip()]
            out = []
            for ln in lines[-limit:]:
                try:
                    out.append(json.loads(ln))
                except Exception:
                    pass
            return out
        except Exception:
            return []

    def summary(self):
        return {
            "media": self.media_name,
            "has_cfg": self._b.exists(self.cfg_path),
            "has_weather": self._b.exists(self.weather_path),
            "hist_bytes": self._b.file_size(self.hist_path),
        }
