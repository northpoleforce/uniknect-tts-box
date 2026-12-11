# tts_sensors.py - 板载传感器融合（AHT20 室内温湿度 + LIS2DH12 敲击重播 + GL5528 夜间降音 + SW 按键 + LED/LCD）

import math
import time

try:
    import machine
except ImportError:
    machine = None


def _ticks_ms():
    if hasattr(time, "ticks_ms"):
        return time.ticks_ms()
    return int(time.monotonic() * 1000)


def _ticks_diff(a, b):
    if hasattr(time, "ticks_diff"):
        return time.ticks_diff(a, b)
    return a - b


class TapDetector:
    """
    基于 LIS2DH12 三轴加速度的「敲击机身重播」检测器：
    - 同时跟踪重力基准偏移 |mag - 9.81| 与相邻帧瞬态跳变 |mag - prev_mag|；
    - 超过门限且距上次触发超过冷却窗口，即判定为一次有效敲击。
    """

    def __init__(self, threshold=2.8, cooldown_ms=2500):
        self.threshold = float(threshold)
        self.cooldown_ms = int(cooldown_ms)
        self._last_mag = None
        self._last_tap_ms = -100000
        self.last_delta = 0.0

    def update(self, ax, ay, az, now_ms=None):
        if now_ms is None:
            now_ms = _ticks_ms()
        mag = math.sqrt(ax * ax + ay * ay + az * az)
        if self._last_mag is None:
            self._last_mag = mag
            self.last_delta = round(abs(mag - 9.81), 2)
            return False
        step_delta = abs(mag - self._last_mag)
        grav_delta = abs(mag - 9.81)
        self._last_mag = mag
        eff = max(step_delta, grav_delta)
        self.last_delta = round(eff, 2)
        if eff >= self.threshold and _ticks_diff(now_ms, self._last_tap_ms) >= self.cooldown_ms:
            self._last_tap_ms = now_ms
            return True
        return False


class LightHysteresis:
    """
    GL5528 光敏电阻昼夜滞回判定器：
    - 经 QADP-EC200U-Arduino V1.1 原理图 Sheet 3 实证：
      GND -- R316(GL5528) -- AD5(PC5) -- R315(10K) -- VDD_3V3
      因此暗态电阻升高 -> AD5 电压升高（dark_v_on ~ 2.45V）；亮态电压降低（dark_v_off ~ 2.15V）。
    - 支持 `high_is_dark=False` 反向适配外接分压模块。
    """

    def __init__(self, dark_v_on=2.45, dark_v_off=2.15, high_is_dark=True):
        self.dark_v_on = float(dark_v_on)
        self.dark_v_off = float(dark_v_off)
        self.high_is_dark = bool(high_is_dark)
        self.is_dark = False

    def configure(self, dark_v_on, dark_v_off, high_is_dark=True):
        self.dark_v_on = float(dark_v_on)
        self.dark_v_off = float(dark_v_off)
        self.high_is_dark = bool(high_is_dark)

    def update(self, voltage):
        if voltage is None:
            return self.is_dark
        v = float(voltage)
        if self.high_is_dark:
            if not self.is_dark and v >= self.dark_v_on:
                self.is_dark = True
            elif self.is_dark and v <= self.dark_v_off:
                self.is_dark = False
        else:
            if not self.is_dark and v <= self.dark_v_on:
                self.is_dark = True
            elif self.is_dark and v >= self.dark_v_off:
                self.is_dark = False
        return self.is_dark


class BoxSensors:
    """统一管理 UniKnect Gen1 Pro 的传感器、按键、LED 与可选 ST7735 LCD。"""

    def __init__(self, enable_lcd=False, tap_threshold=2.8, tap_cooldown_ms=2500, dark_v_on=2.45, dark_v_off=2.15, high_is_dark=True):
        self.led_green = None
        self.led_blue = None
        self.led_red = None
        self.sw = None
        self.aht = None
        self.imu = None
        self.ldr = None
        self.lcd = None

        self.tap = TapDetector(threshold=tap_threshold, cooldown_ms=tap_cooldown_ms)
        self.light = LightHysteresis(dark_v_on=dark_v_on, dark_v_off=dark_v_off, high_is_dark=high_is_dark)

        self._sw_down_ms = None
        self._pending_btn = None
        self.last_temp = None
        self.last_humi = None
        self.last_lux_v = None

        if machine is not None:
            self._init_gpio()
            self._init_i2c_adc()
            if enable_lcd:
                self._init_lcd()

    def _init_gpio(self):
        try:
            self.led_green = machine.Pin("LED_GREEN", machine.Pin.OUT, value=0)
            self.led_blue = machine.Pin("LED_BLUE", machine.Pin.OUT, value=0)
            self.led_red = machine.Pin("LED_RED", machine.Pin.OUT, value=0)
            self.sw = machine.Pin("SW", machine.Pin.IN)
        except Exception as e:
            print("[SENSOR] GPIO warn:", e)

    def _init_i2c_adc(self):
        try:
            i2c = machine.I2C(1, freq=400000)
            addrs = i2c.scan()
            if 0x38 in addrs:
                from ahtx0 import AHT20
                self.aht = AHT20(i2c)
            if 0x19 in addrs:
                from lis2dh12 import LIS2DH12
                self.imu = LIS2DH12(i2c)
        except Exception as e:
            print("[SENSOR] I2C warn:", e)

        try:
            self.ldr = machine.ADC(machine.Pin("C5"))
        except Exception as e:
            print("[SENSOR] ADC warn:", e)

    def _init_lcd(self):
        try:
            from st7735 import LCD
            spi = machine.SPI(1, baudrate=10000000, polarity=0, phase=0)
            lcd = LCD(spi, dc_pin="F12", cs_pin="D14")
            lcd.set_rotation(3)
            lcd.fill_screen(lcd.BLACK)
            lcd.show_string(0, 2, "TTS Box v1.0", lcd.CYAN, lcd.BLACK, 16)
            lcd.flush()
            self.lcd = lcd
        except Exception as e:
            print("[LCD] skip:", e)
            self.lcd = None

    def poll_button(self):
        """轮询蓝色用户按键 SW：短按 (<1.2s) 重播，长按 (>=1.2s) 切模式。"""
        if self.sw is None:
            return None
        pressed = self.sw.value() == 1
        now = _ticks_ms()
        if pressed and self._sw_down_ms is None:
            self._sw_down_ms = now
        elif not pressed and self._sw_down_ms is not None:
            dur = _ticks_diff(now, self._sw_down_ms)
            self._sw_down_ms = None
            if dur >= 1200:
                self._pending_btn = "long"
            elif dur >= 50:
                self._pending_btn = "short"
        btn = self._pending_btn
        self._pending_btn = None
        return btn

    def poll_tap(self, enabled=True):
        """轮询 LIS2DH12 加速度计检测敲击机身。"""
        if not enabled or self.imu is None:
            return False
        try:
            ax, ay, az = self.imu.acceleration
            return self.tap.update(ax, ay, az)
        except Exception:
            return False

    def read_indoor(self):
        """读取板载 AHT20-F 室内温湿度 -> (temp_c, humi_pct)。"""
        if self.aht is None:
            return self.last_temp, self.last_humi
        try:
            self.last_temp = round(float(self.aht.temperature), 1)
            self.last_humi = round(float(self.aht.relative_humidity), 1)
        except Exception:
            pass
        return self.last_temp, self.last_humi

    def read_light_voltage(self):
        """读取板载 GL5528 光敏电阻分压 (0~3.3V)。"""
        if self.ldr is None:
            return self.last_lux_v
        try:
            val12 = (self.ldr.read_u16() >> 4) & 0x0FFF
            self.last_lux_v = round((val12 * 3.3) / 4095.0, 2)
        except Exception:
            pass
        return self.last_lux_v

    def poll_light(self):
        """采集光敏电压并更新昼夜状态 -> (voltage, is_dark)。"""
        v = self.read_light_voltage()
        is_dark = self.light.update(v)
        return v, is_dark

    def set_leds(self, online=False, speaking=False, offline_or_cached=False):
        if self.led_green is not None:
            self.led_green.value(1 if online else 0)
        if self.led_blue is not None:
            self.led_blue.value(1 if speaking else 0)
        if self.led_red is not None:
            self.led_red.value(1 if offline_or_cached else 0)

    def update_lcd(self, mode, city, out_temp, in_temp, in_humi, online, cached, is_dark, spk_vol):
        if self.lcd is None:
            return
        try:
            lcd = self.lcd
            lcd.fill_rectangle(0, 22, 160, 106, lcd.BLACK)
            m_str = "MODE:%-7s %s" % (mode.upper(), "N" if is_dark else "D")
            lcd.show_string(0, 24, m_str, lcd.YELLOW, lcd.BLACK, 16)
            o_str = "OUT:%sC %s" % ("%.1f" % out_temp if out_temp is not None else "--", "CACHE" if cached else "LIVE")
            i_str = "IN :%sC %s%%" % (
                "%.1f" % in_temp if in_temp is not None else "--",
                "%.0f" % in_humi if in_humi is not None else "--",
            )
            n_str = "NET:%s VOL:%d/5" % ("ON " if online else "OFF", spk_vol)
            lcd.show_string(0, 48, o_str, lcd.CYAN if not cached else lcd.RED, lcd.BLACK, 12)
            lcd.show_string(0, 68, i_str, lcd.WHITE, lcd.BLACK, 12)
            lcd.show_string(0, 88, n_str, lcd.GREEN if online else lcd.RED, lcd.BLACK, 12)
            lcd.flush()
        except Exception:
            pass

    def deinit(self):
        self.set_leds(False, False, False)
