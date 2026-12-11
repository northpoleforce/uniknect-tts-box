# tts_clock.py - 设备端时钟同步与本地时间格式化（兼容 STM32 2000 纪元与 CPython 1970 纪元）

import time

try:
    import usocket as socket
except ImportError:
    import socket

try:
    import machine
except ImportError:
    machine = None

_MONTHS = {
    "Jan": 1, "Feb": 2, "Mar": 3, "Apr": 4, "May": 5, "Jun": 6,
    "Jul": 7, "Aug": 8, "Sep": 9, "Oct": 10, "Nov": 11, "Dec": 12,
}

_MP_EPOCH_OFFSET = 946684800 if time.gmtime(0)[0] == 2000 else 0


def unix_now():
    """返回标准 Unix UTC 秒级时间戳。"""
    return int(time.time()) + _MP_EPOCH_OFFSET


def is_clock_valid(unix_ts=None):
    ts = unix_now() if unix_ts is None else int(unix_ts)
    return ts >= 1704067200  # >= 2024-01-01T00:00:00Z


def unix_to_tuple(unix_ts, tz_offset_h=0):
    """将标准 Unix UTC 秒数转为目标时区的 (year, month, day, hour, minute, second)。"""
    shifted = int(unix_ts) + int(tz_offset_h * 3600) - _MP_EPOCH_OFFSET
    lt = time.gmtime(shifted)
    return lt[0], lt[1], lt[2], lt[3], lt[4], lt[5]


def tuple_to_unix_utc(dt_tuple):
    """将 UTC (y, m, d, hh, mm, ss) 转为标准 Unix 秒时间戳。"""
    y, m, d, hh, mm, ss = dt_tuple[:6]
    # 使用不依赖平台 mktime 时区差异的纯整数算法（Howard Hinnant civil-from-days 逆变换）
    yr = y - (1 if m <= 2 else 0)
    era = yr // 400
    yoe = yr - era * 400
    doy = (153 * (m + (9 if m <= 2 else -3)) + 2) // 5 + d - 1
    doe = yoe * 365 + yoe // 4 - yoe // 100 + doy
    days = era * 146097 + doe - 719468
    return days * 86400 + hh * 3600 + mm * 60 + ss


def format_local_iso(unix_ts, tz_offset_h=8):
    y, m, d, hh, mm, ss = unix_to_tuple(unix_ts, tz_offset_h)
    return "%04d-%02d-%02d %02d:%02d:%02d" % (y, m, d, hh, mm, ss)


def format_spoken_time(unix_ts, tz_offset_h=8):
    """生成适合中文 TTS 朗读的时间描述，例如 '12月5日18点05分'。"""
    y, m, d, hh, mm, ss = unix_to_tuple(unix_ts, tz_offset_h)
    if mm == 0:
        return "%d月%d日%d点整" % (m, d, hh)
    return "%d月%d日%d点%02d分" % (m, d, hh, mm)


def today_mmdd(unix_ts, tz_offset_h=8):
    _, m, d, _, _, _ = unix_to_tuple(unix_ts, tz_offset_h)
    return "%02d-%02d" % (m, d)


def today_yyyymmdd(unix_ts, tz_offset_h=8):
    y, m, d, _, _, _ = unix_to_tuple(unix_ts, tz_offset_h)
    return "%04d-%02d-%02d" % (y, m, d)


def parse_http_date(date_val):
    """解析 RFC 7231 HTTP Date 头，返回 UTC (y, m, d, hh, mm, ss) 或 None。"""
    if not date_val:
        return None
    try:
        s = date_val.strip()
        if "," in s:
            s = s.split(",", 1)[1].strip()
        parts = s.split()
        if len(parts) < 4:
            return None
        day = int(parts[0])
        month = _MONTHS.get(parts[1])
        year = int(parts[2])
        hms = parts[3].split(":")
        hour, minute, second = int(hms[0]), int(hms[1]), int(hms[2])
        if month is None:
            return None
        if not (2024 <= year <= 2099 and 1 <= day <= 31 and 0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59):
            return None
        return (year, month, day, hour, minute, second)
    except Exception:
        return None


def parse_local_iso_to_utc(iso_str, tz_offset_h=8):
    """解析 Open-Meteo 返回的本地时间串 '2026-12-05T18:00' 为 UTC unix 秒。"""
    if not iso_str or "T" not in iso_str:
        return None
    try:
        date_p, time_p = iso_str.split("T", 1)
        y, m, d = [int(x) for x in date_p.split("-")]
        tparts = time_p.split(":")
        hh = int(tparts[0])
        mm = int(tparts[1]) if len(tparts) > 1 else 0
        ss = int(tparts[2][:2]) if len(tparts) > 2 else 0
        local_sec = tuple_to_unix_utc((y, m, d, hh, mm, ss))
        return local_sec - int(tz_offset_h * 3600)
    except Exception:
        return None


def set_rtc_tuple(dt_tuple):
    """将 UTC (year, month, day, hour, minute, second) 写入 STM32 硬件 RTC。"""
    if machine is None:
        return True
    y, m, d, hh, mm, ss = dt_tuple[:6]
    machine.RTC().datetime((y, m, d, 0, hh, mm, ss, 0))
    return True


def set_rtc_unix(unix_ts):
    return set_rtc_tuple(unix_to_tuple(unix_ts, 0))


def sync_clock_via_http(hosts=("www.baidu.com", "api.open-meteo.com", "example.com"), timeout_s=5):
    """通过纯 ASCII HTTP HEAD 响应 Date 头校准 STM32 RTC（规避 usocket UTF-8 解码问题）。"""
    last_err = "no hosts"
    for host in hosts:
        sock = None
        try:
            addr = socket.getaddrinfo(host, 80)[0][-1]
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.settimeout(timeout_s)
            sock.connect(addr)
            req = "HEAD / HTTP/1.0\r\nHost: %s\r\nConnection: close\r\n\r\n" % host
            sock.send(req.encode("ascii"))
            raw = sock.recv(512)
            txt = raw.decode("utf-8", "ignore") if isinstance(raw, (bytes, bytearray)) else str(raw)
            for line in txt.split("\r\n"):
                if line.lower().startswith("date:"):
                    dt = parse_http_date(line.split(":", 1)[1])
                    if dt is not None:
                        set_rtc_tuple(dt)
                        return True, "http:" + host, format_local_iso(tuple_to_unix_utc(dt), 8)
            last_err = "no Date header from " + host
        except Exception as e:
            last_err = "%s:%s" % (host, e)
        finally:
            if sock is not None:
                try:
                    sock.close()
                except Exception:
                    pass
    return False, last_err, ""
