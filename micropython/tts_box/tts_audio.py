# tts_audio.py - EC200U 原生中文 TTS 引擎封装（支持分句队列、随时打断、光敏昼夜音量调节）

import time


def split_tts_chunks(text, max_chars=36, max_bytes=110):
    """
    将长中文文案按标点自然切分为安全分片（EC200U AT+QTTS 实机测得 >160 字节会返回错误 -3，
    默认按 <=36 字符且 <=110 UTF-8 字节安全切分），避免截断词组并保证长文案稳定连播。
    """
    if not text:
        return []
    cleaned = str(text).replace("\r", " ").replace("\n", "。").strip()
    if not cleaned:
        return []

    def _fits(s):
        return len(s) <= max_chars and len(s.encode("utf-8")) <= max_bytes

    if _fits(cleaned):
        return [cleaned]

    seps = ("。", "！", "？", "；", "，", "!", "?", ";", ",")
    chunks = []
    buf = ""
    for ch in cleaned:
        cand = buf + ch
        if not _fits(cand) and buf.strip():
            chunks.append(buf.strip())
            buf = ch
        else:
            buf = cand
            if ch in seps and len(buf) >= 12:
                chunks.append(buf.strip())
                buf = ""
    if buf.strip():
        chunks.append(buf.strip())

    # 合并较短的相邻片段，减少句间停顿，同时严格守住 max_chars / max_bytes 上限
    merged = []
    for seg in chunks:
        if merged and _fits(merged[-1] + seg):
            merged[-1] = merged[-1] + seg
        else:
            merged.append(seg)
    return merged


def _ticks_ms():
    if hasattr(time, "ticks_ms"):
        return time.ticks_ms()
    return int(time.monotonic() * 1000)


def _ticks_diff(a, b):
    if hasattr(time, "ticks_diff"):
        return time.ticks_diff(a, b)
    return a - b


class TTSAudioEngine:
    """
    管理 quectel.Audio 原生中文 TTS 播报队列与音量策略：
    - 非阻塞驱动：每次 `speak()` 将分句入队，通过 `Audio` 回调事件与 `poll()` 顺序无缝播完；
    - 支持 `interrupt=True` 打断当前播报立即重播新内容；
    - 支持根据 GL5528 昼夜状态自动平滑切换喇叭音量与 TTS 音量；
    - 支持 `audio_cls` 注入，便于 CPython 自动化单测。
    """

    def __init__(self, audio_cls=None):
        if audio_cls is None:
            from quectel import Audio
            audio_cls = Audio
        self._AudioCls = audio_cls
        self._audio = None
        self.ready = False
        self._queue = []
        self._speaking = False
        self._chunk_start_ms = 0
        self._chunk_timeout_ms = 25000
        self._last_end_ms = 0
        self._inter_chunk_gap_ms = 180
        self._pending_next = False
        self.speaker_vol = 4
        self.tts_vol = 80
        self.tts_speed = 50
        self.is_night_vol = False
        self.last_text = ""
        self.play_count = 0

    def init(self):
        try:
            self._audio = self._AudioCls()
            ok = self._audio.init(self._on_event)
            self.ready = bool(ok)
            if self.ready:
                self.set_params(self.speaker_vol, self.tts_vol, self.tts_speed)
            return self.ready
        except Exception as e:
            print("[AUDIO] init err:", e)
            self.ready = False
            return False

    def _on_event(self, evt):
        end_evt = getattr(self._AudioCls, "TTS_END", 2)
        stop_evt = getattr(self._AudioCls, "TTS_STOP", 3)
        if evt in (end_evt, stop_evt):
            self._speaking = False
            self._last_end_ms = _ticks_ms()
            if evt == end_evt and self._queue:
                self._pending_next = True

    @property
    def is_speaking(self):
        return self._speaking or bool(self._queue)

    def set_params(self, speaker_vol=None, tts_vol=None, tts_speed=None):
        if speaker_vol is not None:
            self.speaker_vol = max(0, min(5, int(speaker_vol)))
            if self.ready:
                try:
                    self._audio.set_speaker_volume(self.speaker_vol)
                except Exception as e:
                    print("[AUDIO] set_speaker_volume warn:", e)
        if tts_vol is not None:
            self.tts_vol = max(0, min(100, int(tts_vol)))
            if self.ready:
                try:
                    self._audio.tts_set_volume(self.tts_vol)
                except Exception as e:
                    print("[AUDIO] tts_set_volume warn:", e)
        if tts_speed is not None:
            self.tts_speed = max(0, min(100, int(tts_speed)))
            if self.ready:
                try:
                    self._audio.tts_set_speed(self.tts_speed)
                except Exception as e:
                    print("[AUDIO] tts_set_speed warn:", e)

    def apply_light_profile(self, is_dark, cfg):
        """根据光敏昼夜判定与配置，自动切换日间/夜间音量。返回是否发生变化。"""
        use_night = bool(cfg.get("auto_night_dim", True)) and bool(is_dark)
        target_spk = cfg.get("night_speaker_vol", 2) if use_night else cfg.get("day_speaker_vol", 4)
        target_tts = cfg.get("night_tts_vol", 40) if use_night else cfg.get("day_tts_vol", 80)
        target_spd = cfg.get("tts_speed", 50)
        changed = (
            use_night != self.is_night_vol
            or int(target_spk) != self.speaker_vol
            or int(target_tts) != self.tts_vol
            or int(target_spd) != self.tts_speed
        )
        self.is_night_vol = use_night
        if changed:
            self.set_params(target_spk, target_tts, target_spd)
        return changed

    def stop(self):
        self._queue = []
        self._pending_next = False
        was_speaking = self._speaking
        self._speaking = False
        if self.ready and was_speaking:
            try:
                self._audio.tts_stop()
            except Exception:
                pass

    def speak(self, text, interrupt=True):
        """
        播报中文文本（非阻塞，自动分句入队）。
        返回 (ok: bool, chunks_count: int)。
        """
        chunks = split_tts_chunks(text)
        if not chunks:
            return False, 0
        self.last_text = str(text)
        self.play_count += 1
        if interrupt:
            self.stop()
            if self.ready:
                time.sleep(0.06)
        self._queue.extend(chunks)
        if not self._speaking:
            self._start_next_chunk()
        return True, len(chunks)

    def _start_next_chunk(self):
        if not self._queue:
            self._speaking = False
            self._pending_next = False
            return False
        seg = self._queue.pop(0)
        self._pending_next = False
        if not self.ready:
            print("[TTS-SIM]", seg)
            self._speaking = False
            return True
        try:
            self._speaking = True
            self._chunk_start_ms = _ticks_ms()
            # 按字数动态估算单句超时保护（每字约 350ms + 5s 裕量）
            self._chunk_timeout_ms = max(10000, len(seg) * 350 + 5000)
            self._audio.tts_play(seg)
            return True
        except Exception as e:
            print("[AUDIO] tts_play err:", e)
            self._speaking = False
            return False

    def poll(self):
        """主循环周期调用，推进多句播报与防卡死超时恢复。"""
        if self._speaking:
            if _ticks_diff(_ticks_ms(), self._chunk_start_ms) > self._chunk_timeout_ms:
                print("[AUDIO] chunk timeout, advancing")
                self._speaking = False
                self._last_end_ms = _ticks_ms()
                self._pending_next = bool(self._queue)
        if not self._speaking and (self._pending_next or self._queue):
            if self._last_end_ms == 0 or _ticks_diff(_ticks_ms(), self._last_end_ms) >= self._inter_chunk_gap_ms:
                self._start_next_chunk()

    def wait_until_idle(self, max_wait_ms=30000):
        """阻塞等待当前队列播报完毕（常用于自检或脚本测试）。"""
        t0 = _ticks_ms()
        while self.is_speaking and _ticks_diff(_ticks_ms(), t0) < max_wait_ms:
            self.poll()
            time.sleep(0.05)
        return not self.is_speaking

    def mic_echo_selftest(self, filename="tts_selftest.wav", record_s=2):
        """可选：板载 MIC 录音并由功放回放，用于硬件音频通路验收。"""
        if not self.ready:
            return False, "audio not ready"
        try:
            self.stop()
            self._audio.record_start(filename)
            time.sleep(record_s)
            self._audio.record_stop()
            time.sleep(0.2)
            self._audio.play_local(filename, False)
            return True, "playing " + filename
        except Exception as e:
            return False, str(e)

    def deinit(self):
        self.stop()
        if self._audio is not None and self.ready:
            try:
                self._audio.deinit()
            except Exception:
                pass
        self.ready = False
