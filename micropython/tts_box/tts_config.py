# tts_config.py - TTS 天气/签到播报盒默认配置（无硬编码私密 API Key）

DEVICE_ID = "tts_box_01"

# MQTT 公网默认配置（支持通过远程 CMS 或配置文件覆盖）
MQTT_BROKER = "broker.emqx.io"
MQTT_PORT = 1883
MQTT_USER = None
MQTT_PASS = None
MQTT_KEEPALIVE = 60
MQTT_TOPIC_PREFIX = "uniknect/tts_box"

# 天气 API（Open-Meteo 官方公开气象接口，免 API Key，官方文档见 https://open-meteo.com/en/docs）
WEATHER_HTTP_BASE = "http://api.open-meteo.com/v1/forecast"
WEATHER_HTTPS_BASE = "https://api.open-meteo.com/v1/forecast"
WEATHER_CA_PATH = "/flash/openmeteo_ca.pem"  # 如放置根证书则优先走 HTTPS TLS

# 运行节奏参数
WEATHER_REFRESH_S = 900       # 15 分钟自动刷新一次天气
HEARTBEAT_S = 30              # 30 秒上报一次遥测状态
LIGHT_POLL_MS = 1500          # 1.5 秒检测一次光敏电阻
SCHEDULE_POLL_MS = 5000       # 5 秒检查一次多时段播报计划
MAIN_TICK_MS = 50             # 主循环 50ms 节拍（保证按键/敲击响应灵敏）

# 可选外设开关
ENABLE_LCD = False            # 默认关闭以节省 40KB RAM；接入 ST7735 屏幕时可设为 True
ENABLE_GNSS = False           # 文档注明非必需；设为 True 且接无源 GNSS 天线可自动获取本地坐标

# 持久化默认配置字典（远程 CMS 修改后会写入 SD/UFS，掉电不丢失）
def default_runtime_config():
    return {
        "device_id": DEVICE_ID,
        "mode": "combo",  # weather | checkin | combo
        "city": "上海",
        "lat": 31.2304,
        "lon": 121.4737,
        "tz_offset_h": 8,
        "welcome_text": "欢迎打卡，祝你今天工作顺利，心情愉快！",
        "boot_autoplay": True,
        "auto_night_dim": True,
        "ldr_high_is_dark": True,  # 原理图实证: GND - GL5528 - AD5 - 10K - 3.3V，暗态电压高
        "dark_v_on": 2.45,
        "dark_v_off": 2.15,
        "day_speaker_vol": 4,      # 0~5
        "day_tts_vol": 80,         # 0~100
        "night_speaker_vol": 2,    # 0~5
        "night_tts_vol": 40,       # 0~100
        "tts_speed": 50,           # 0~100
        "tap_enabled": True,
        "tap_threshold": 2.8,      # LIS2DH12 敲击加速度瞬态门限 (m/s^2)
        "tap_cooldown_ms": 2500,
        "schedules": [
            {
                "id": "morning",
                "label": "到岗早安",
                "enabled": True,
                "hour": 8,
                "minute": 30,
                "text": "早上好，欢迎到岗打卡！新的一天元气满满。",
                "include_weather": True,
                "include_indoor": True,
            },
            {
                "id": "lunch",
                "label": "午饭提醒",
                "enabled": True,
                "hour": 12,
                "minute": 0,
                "text": "中午好，到了午饭休息时间，记得按时吃饭，适当放松一下。",
                "include_weather": False,
                "include_indoor": True,
            },
            {
                "id": "evening",
                "label": "下班祝福",
                "enabled": True,
                "hour": 18,
                "minute": 0,
                "text": "辛苦一天了，到了下班时间，祝你归途愉快，注意安全。",
                "include_weather": True,
                "include_indoor": False,
            },
        ],
        "holidays": {
            "01-01": "元旦快乐，祝你新年万事顺意！",
            "03-08": "女神节快乐，祝你芳华自在！",
            "05-01": "劳动节快乐，致敬每一位奋斗者！",
            "06-01": "儿童节快乐，愿你永葆童心！",
            "07-01": "建党节快乐，不忘初心砥砺前行！",
            "09-10": "教师节快乐，感恩每一位引路人！",
            "10-01": "国庆节快乐，祝祖国繁荣昌盛！",
            "12-25": "圣诞快乐，愿你平安喜乐！",
        },
    }
