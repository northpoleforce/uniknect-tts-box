# tts_weather.py - Open-Meteo 实时天气拉取与中文播报文案合成
# 官方天气接口文档（已实机核验）: https://open-meteo.com/en/docs

import tts_clock
import tts_config

try:
    import urequests
except ImportError:
    urequests = None


# WMO 天气现象代码 -> 中文自然口语描述（对应 Open-Meteo 官方 WMO 表）
WMO_TEXT = {
    0: "晴朗",
    1: "大部晴朗",
    2: "多云",
    3: "阴天",
    45: "有雾",
    48: "冻雾",
    51: "小毛毛雨",
    53: "毛毛雨",
    55: "浓毛毛雨",
    56: "冻毛毛雨",
    57: "强冻毛毛雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    66: "小冻雨",
    67: "强冻雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    77: "雪粒",
    80: "小阵雨",
    81: "阵雨",
    82: "强阵雨",
    85: "小阵雪",
    86: "大阵雪",
    95: "雷阵雨",
    96: "雷阵雨伴冰雹",
    99: "强雷阵雨伴冰雹",
}


def wmo_to_cn(code):
    try:
        c = int(code)
    except Exception:
        return "天气未知"
    return WMO_TEXT.get(c, "多云")


def _read_ca_file(path):
    if not path:
        return None
    try:
        with open(path, "r") as f:
            data = f.read()
            return data if data and "BEGIN CERTIFICATE" in data else None
    except Exception:
        return None


def build_open_meteo_url(lat, lon, use_https=False):
    base = tts_config.WEATHER_HTTPS_BASE if use_https else tts_config.WEATHER_HTTP_BASE
    return (
        "%s?latitude=%.4f&longitude=%.4f"
        "&current=temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m"
        "&daily=temperature_2m_max,temperature_2m_min,weather_code"
        "&timezone=Asia%%2FShanghai&forecast_days=1"
    ) % (base, float(lat), float(lon))


def parse_open_meteo_payload(data, city="上海", lat=31.2304, lon=121.4737, tz_offset_h=8):
    cur = data.get("current") or {}
    daily = data.get("daily") or {}

    temp = cur.get("temperature_2m")
    humi = cur.get("relative_humidity_2m")
    wmo = cur.get("weather_code", 0)
    wind = cur.get("wind_speed_10m")
    obs_time = cur.get("time", "")

    t_min_list = daily.get("temperature_2m_min") or []
    t_max_list = daily.get("temperature_2m_max") or []
    d_wmo_list = daily.get("weather_code") or []

    t_min = t_min_list[0] if t_min_list else None
    t_max = t_max_list[0] if t_max_list else None
    d_wmo = d_wmo_list[0] if d_wmo_list else wmo

    fetched_ts = tts_clock.unix_now()
    if not tts_clock.is_clock_valid(fetched_ts) and obs_time:
        parsed_utc = tts_clock.parse_local_iso_to_utc(obs_time, tz_offset_h)
        if parsed_utc is not None:
            fetched_ts = parsed_utc
            tts_clock.set_rtc_unix(parsed_utc)

    return {
        "city": city,
        "lat": round(float(lat), 4),
        "lon": round(float(lon), 4),
        "temp": round(float(temp), 1) if temp is not None else None,
        "humi": int(round(float(humi))) if humi is not None else None,
        "wind_kmh": round(float(wind), 1) if wind is not None else None,
        "wmo_code": int(wmo) if wmo is not None else 0,
        "weather_text": wmo_to_cn(wmo),
        "temp_min": round(float(t_min), 1) if t_min is not None else None,
        "temp_max": round(float(t_max), 1) if t_max is not None else None,
        "daily_weather_text": wmo_to_cn(d_wmo),
        "obs_time": obs_time,
        "fetched_ts": fetched_ts,
        "fetched_local": tts_clock.format_local_iso(fetched_ts, tz_offset_h),
        "source": "open-meteo",
    }


def fetch_weather(lat, lon, city="上海", tz_offset_h=8, ca_path=None, timeout=12, http_get=None, retries=2, prefer_https=False):
    """
    从 Open-Meteo 拉取实时天气。
    - prefer_https=True 且提供有效 CA 根证书文件时优先尝试 HTTPS TLS，失败或无证书时回退明文 HTTP；
    - 内置蜂窝瞬态断连重试（应对海外链路 BadStatusLine / EOF）；
    - 返回 (weather_dict, err_msg)。
    """
    import gc
    import time

    getter = http_get or (urequests.get if urequests is not None else None)
    if getter is None:
        return None, "urequests unavailable"

    ca_pem = _read_ca_file(ca_path or tts_config.WEATHER_CA_PATH) if prefer_https else None
    attempts = []
    if ca_pem:
        attempts.append((build_open_meteo_url(lat, lon, use_https=True), {"ca": ca_pem}))
    attempts.append((build_open_meteo_url(lat, lon, use_https=False), None))

    headers = {"Connection": "close", "User-Agent": "UniKnect-TTSBox/1.0"}
    last_err = "unknown"
    for url, ssl_params in attempts:
        for attempt_idx in range(retries + 1):
            resp = None
            try:
                gc.collect()
                if ssl_params is not None:
                    resp = getter(url, timeout=timeout, headers=headers, ssl_params=ssl_params)
                else:
                    resp = getter(url, timeout=timeout, headers=headers)
                if resp.status_code != 200:
                    last_err = "HTTP %s" % resp.status_code
                else:
                    payload = resp.json()
                    return parse_open_meteo_payload(payload, city=city, lat=lat, lon=lon, tz_offset_h=tz_offset_h), ""
            except Exception as e:
                last_err = str(e)
            finally:
                if resp is not None:
                    try:
                        resp.close()
                    except Exception:
                        pass
            if attempt_idx < retries:
                time.sleep(0.4)
    return None, last_err


def _fmt_num(val):
    if val is None:
        return ""
    f = float(val)
    if abs(f - int(f)) < 0.05:
        return str(int(round(f)))
    return "%.1f" % f


def compose_indoor_phrase(indoor_temp, indoor_humi):
    parts = []
    if indoor_temp is not None:
        parts.append("室内温度%s度" % _fmt_num(indoor_temp))
    if indoor_humi is not None:
        parts.append("湿度百分之%s" % _fmt_num(indoor_humi))
    if not parts:
        return ""
    return "，".join(parts) + "。"


def compose_weather_speech(weather, indoor_temp=None, indoor_humi=None, is_cached=False, tz_offset_h=8):
    """合成自然流畅的中文天气播报文案（断网时自动声明缓存时间）。"""
    indoor = compose_indoor_phrase(indoor_temp, indoor_humi)
    if not weather:
        if indoor:
            return "当前网络离线且暂无天气缓存。为您播报本机实测，" + indoor
        return "当前网络离线，且暂无天气缓存，请检查蜂窝网络后重试。"

    city = weather.get("city") or "本地"
    wtxt = weather.get("weather_text") or "晴"
    temp = weather.get("temp")
    t_min = weather.get("temp_min")
    t_max = weather.get("temp_max")
    wind = weather.get("wind_kmh")

    segs = []
    if is_cached:
        ts = weather.get("fetched_ts")
        if ts and tts_clock.is_clock_valid(ts):
            t_label = tts_clock.format_spoken_time(ts, tz_offset_h)
        else:
            t_label = (weather.get("obs_time") or "此前").replace("T", " ")
        segs.append("当前网络离线，为您播报%s缓存的%s天气：" % (t_label, city))
    else:
        segs.append("今日%s天气%s" % (city, wtxt))

    if is_cached:
        segs.append("天气%s" % wtxt)
    if temp is not None:
        segs.append("当前气温%s度" % _fmt_num(temp))
    if t_min is not None and t_max is not None:
        segs.append("今日最低%s度，最高%s度" % (_fmt_num(t_min), _fmt_num(t_max)))
    if wind is not None and wind >= 18.0:
        segs.append("风速每小时%s公里，外出请注意防风" % _fmt_num(wind))

    body = "，".join(segs) + "。"
    if weather.get("wmo_code", 0) in (51, 53, 55, 61, 63, 65, 80, 81, 82, 95, 96, 99):
        body += "出门请记得带伞。"
    if indoor:
        body += "当前" + indoor
    return body


def match_holiday(holidays, unix_ts=None, tz_offset_h=8):
    if not holidays:
        return ""
    ts = tts_clock.unix_now() if unix_ts is None else unix_ts
    if not tts_clock.is_clock_valid(ts):
        return ""
    mmdd = tts_clock.today_mmdd(ts, tz_offset_h)
    return holidays.get(mmdd, "")


def compose_checkin_speech(
    welcome_text,
    slot=None,
    holiday_text="",
    indoor_temp=None,
    indoor_humi=None,
    weather=None,
    is_cached=False,
    include_weather=False,
    tz_offset_h=8,
    user_name="",
):
    """合成签到/多时段/节日播报文案。"""
    parts = []
    if user_name:
        parts.append("%s，欢迎打卡！" % user_name)
    if slot and slot.get("text"):
        parts.append(slot["text"].strip())
    elif welcome_text:
        parts.append(welcome_text.strip())
    else:
        parts.append("欢迎打卡！")

    if holiday_text:
        parts.append(holiday_text.strip())

    if include_weather and weather:
        parts.append(
            compose_weather_speech(
                weather,
                indoor_temp=None,
                indoor_humi=None,
                is_cached=is_cached,
                tz_offset_h=tz_offset_h,
            )
        )

    indoor = compose_indoor_phrase(indoor_temp, indoor_humi)
    if indoor:
        parts.append("当前" + indoor)

    return "".join(parts)


def compose_combo_speech(
    welcome_text,
    weather,
    indoor_temp=None,
    indoor_humi=None,
    holiday_text="",
    is_cached=False,
    tz_offset_h=8,
):
    """合成上电综合播报（欢迎词 + 节日祝福 + 天气摘要 + 室内传感器读数）。"""
    parts = []
    if welcome_text:
        parts.append(welcome_text.strip())
    if holiday_text:
        parts.append(holiday_text.strip())
    parts.append(
        compose_weather_speech(
            weather,
            indoor_temp=indoor_temp,
            indoor_humi=indoor_humi,
            is_cached=is_cached,
            tz_offset_h=tz_offset_h,
        )
    )
    return "".join(parts)
