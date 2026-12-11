# 系统架构、流程图与通信协议

本文说明端云整体方案框图、设备端 50ms 非阻塞主循环、端云交互时序、4 段关键代码实现，以及 MQTT 与 HTTP REST 接口协议。

## 系统方案框图

整个系统分为设备端、通信层、CMS 服务端和浏览器控制端四个部分。设备端只依赖 4G 网络独立工作，服务端基于 Python 标准库与内置 SQLite，可在本地电脑运行，也可挂在公网 Linux 主机的 Nginx 子路径 `/tts/` 下对外提供 HTTPS 访问。

```mermaid
flowchart TB
    subgraph EDGE["设备端：UniKnect Gen1 Pro（STM32F413 + EC200U）"]
        direction LR
        SENS["板载传感器与交互<br/>AHT20 · LIS2DH12 · GL5528<br/>SW 按键 · 三色 LED · 可选 LCD"]
        CLK["时钟与三级存储<br/>HTTP Date 校时（UTC+8）<br/>SD 卡 / UFS / /flash 自动降级"]
        APP["主控状态机与天气文案<br/>天气 / 签到 / 综合三模式<br/>多时段去重 · 节日表 · MQTT 指令"]
        AUDIO["EC200U 原生中文 TTS<br/>标点分句（不超过 36 字 / 110B）<br/>180ms 队列 · 光敏夜降音输出至 J402"]
        SENS --> APP
        CLK <--> APP
        APP --> AUDIO
    end

    subgraph NET["通信层（4G Cat.1）"]
        direction LR
        OM["Open-Meteo 公开天气接口<br/>open-meteo.com（免 Key）"]
        BROKER["MQTT Broker（双通道兼容）<br/>broker.emqx.io:1883 或私有 Mosquitto<br/>主题 uniknect/tts_box/设备ID"]
    end

    subgraph CMS["云端与本地 CMS 后端（Python 标准库 + SQLite）"]
        direction LR
        SRV["tts_cms_server.py + tts_cms_core.py<br/>独立监听 127.0.0.1:8089 · Nginx 挂载 /tts/<br/>多 Broker 桥接 · HTTPS 天气中继"]
        SIM["simulate_tts_box.py<br/>无硬件虚拟播报盒仿真器"]
    end

    subgraph UI["浏览器控制台（web/tts_box.html · 明亮液态玻璃界面）"]
        WEB["适配手机与桌面端 · 相对路径 API<br/>改欢迎词 · 临时插播 · 签到打卡 · 切城市 · 时段试播 · 节日表 · 模拟断网"]
    end

    APP -->|"4G HTTP 直连"| OM
    APP <-->|"4G MQTT 双向收发"| BROKER
    SRV -->|"直连超时时 HTTPS 中继"| OM
    SRV <-->|"MQTT 双向桥接"| BROKER
    SIM -.->|"无硬件演示"| BROKER
    SRV <-->|"HTTPS / REST API"| WEB
```

## 固件主循环与端云交互流程

设备端主程序运行单线程 50ms 非阻塞事件循环。上电先加载本地持久化配置并完成 4G 注网、校时和首次播报，进入主循环后按节拍轮询语音队列、物理按键、敲击检测、MQTT 指令、光敏电阻、多时段计划与定时天气刷新。

```mermaid
flowchart TD
    START(["上电启动 main.py 延时 1.5 秒"]) --> LOAD["初始化三级存储 SD / UFS / flash<br/>加载配置 tts_cfg.json 与天气缓存"]
    LOAD --> HW["初始化 AHT20 / LIS2DH12 / GL5528 / SW / LED<br/>初始化 EC200U 原生中文 TTS"]
    HW --> NET["4G Cat.1 注网 + HTTP Date 校时（UTC+8）<br/>连接 MQTT Broker"]
    NET --> WEATHER["拉取 Open-Meteo 实时天气<br/>失败则发 weather_req 请 CMS HTTPS 中继"]
    WEATHER --> BOOTPLAY["合成开机欢迎词 + 天气 + 室内温湿度<br/>安全分句（不超过 110B）播报并上报状态"]
    BOOTPLAY --> LOOP{"每 50ms 轮询主循环 step"}

    LOOP --> G1["音频与物理交互<br/>TTS 队列 180ms 推进 · SW 短按重播 / 长按满 1.2 秒切模式<br/>LIS2DH12 敲击达 2.8 m/s² 触发重播"]
    LOOP --> G2["远程通信调度<br/>MQTT check_msg 处理改欢迎词 / 插播 / 切城 / 试播 / 模拟断网<br/>断线每 10 秒自动重连"]
    LOOP --> G3["环境感知与定时播报<br/>每 1.5 秒采 GL5528 光敏滞回切昼夜音量<br/>每 5 秒核对 08:30 / 12:00 / 18:00 当日去重计划"]
    LOOP --> G4["后台维护任务<br/>每 15 分钟自动刷新天气<br/>每 30 秒上报遥测心跳并执行 gc.collect"]

    G1 --> LOOP
    G2 --> LOOP
    G3 --> LOOP
    G4 --> LOOP
```

天气中继兜底与网页远程修改欢迎词的端云交互时序如下：

```mermaid
sequenceDiagram
    autonumber
    participant Phone as 手机 / 电脑 Web 控制台
    participant CMS as 云端或本地 CMS 后端
    participant MQTT as MQTT Broker
    participant Device as TTS 播报盒（STM32 + EC200U）
    participant OM as Open-Meteo API

    Note over Device,OM: 正常拉天气与中继兜底
    Device->>OM: 4G HTTP GET 实时天气
    alt 4G 直连返回 200
        OM-->>Device: 返回天气 JSON 并更新本地缓存
    else 海外链路抖动超时
        Device->>MQTT: 上报 weather_req 请求
        MQTT->>CMS: 收到中继请求
        CMS->>OM: 服务端 HTTPS 拉取最新天气
        OM-->>CMS: 返回天气数据
        CMS->>MQTT: 下发 push_weather 指令
        MQTT->>Device: 更新缓存并播报
    end

    Note over Phone,Device: 网页远程修改欢迎词
    Phone->>CMS: 点击「保存欢迎词并立即播报」
    CMS->>MQTT: 下发 set_welcome 改词指令与 play 标记
    MQTT->>Device: 4G 下行送达
    Device->>Device: 写入本地存储，打断当前语音并播报新词
    Device->>MQTT: 上报最新 state 和 event
    MQTT->>CMS: 写入 SQLite 并刷新页面时间线
```

## 关键代码导读

### 1. 标点感知的 TTS 安全分句（`micropython/tts_box/tts_audio.py`）

EC200U 单次 `tts_play()` 超过 160 UTF-8 字节会直接返回错误码 `-3`。`split_tts_chunks()` 按标点把长文本切成不超过 36 个字符且不超过 110 字节的片段，再把相邻短片合并回整句，交给后台队列间隔 180ms 顺序播完：

```python
def split_tts_chunks(text, max_chars=36, max_bytes=110):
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

    merged = []
    for seg in chunks:
        if merged and _fits(merged[-1] + seg):
            merged[-1] = merged[-1] + seg
        else:
            merged.append(seg)
    return merged
```

### 2. 敲击检测与光敏滞回滤波（`micropython/tts_box/tts_sensors.py`）

`TapDetector` 同时比较合加速度相对上一帧的跳变与相对 9.81 m/s² 重力基准的偏移，配合 2.5 秒冷却防抖。`LightHysteresis` 按原理图暗态高电压的极性在 2.45V 与 2.15V 之间留出 0.30V 滞回区，避免人影晃过造成音量来回跳动：

```python
class TapDetector:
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
```

### 3. 三级自适应存储（`micropython/tts_box/tts_storage.py`）

初始化时按 `SD:`、`UFS:`（需通过 `File.statvfs("UFS")` 确认剩余空间满 16KB）、STM32 `/flash` 依次选择存储介质，避免单板切换多个项目导致 UFS 空间不足写配置失败。读取模组文件时先 `seek(0, SEEK_END)` 获取精确大小，严格按剩余长度读取，绝不在 EOF 处多读一次。

### 4. 非阻塞主调度（`micropython/tts_box/tts_box_app.py`）

`step()` 每 50ms 执行一轮：每圈必检 TTS 队列、物理按键 SW、LIS2DH12 敲击和 MQTT `check_msg()`，再按毫秒时间戳分频调度光敏采样（1.5s）、多时段核对（5s）、天气定时刷新（15min）和遥测心跳加 `gc.collect()`（30s）。

## MQTT 通信协议

默认主题前缀为 `uniknect/tts_box`，默认设备 ID 为 `tts_box_01`：

- 下行控制：`uniknect/tts_box/<device_id>/cmd`
- 上行状态：`uniknect/tts_box/<device_id>/state`
- 上行事件：`uniknect/tts_box/<device_id>/event`

支持以下 15 类 JSON 控制指令：

| `cmd` 指令 | 示例 JSON 载荷 | 设备端行为 |
| :--- | :--- | :--- |
| `set_welcome` | `{"cmd":"set_welcome","text":"欢迎莅临指导！","play":true}` | 持久化新欢迎词，可选立刻打断播报 |
| `speak` | `{"cmd":"speak","text":"临时通知：下午两点开会"}` | 临时插播任意中文文案，不覆盖原欢迎词 |
| `replay` | `{"cmd":"replay","mode":"weather"}` | 重播当前模式或指定模式的内容 |
| `set_mode` | `{"cmd":"set_mode","mode":"checkin","play":true}` | 切换 `weather` / `checkin` / `combo` 模式并持久化 |
| `set_location` | `{"cmd":"set_location","city":"北京","lat":39.9042,"lon":116.4074,"refresh":true,"play":true}` | 切换目标城市坐标、刷新天气并播报 |
| `refresh_weather` | `{"cmd":"refresh_weather","play":true}` | 立即刷新天气，直连超时时自动触发 CMS 中继 |
| `push_weather` | `{"cmd":"push_weather","weather":{...},"play":true}` | 接收 CMS 中继回推的天气并更新本地缓存 |
| `set_audio` | `{"cmd":"set_audio","day_speaker_vol":4,"night_speaker_vol":2,"tts_speed":50,"auto_night_dim":true}` | 调整昼夜音量、语速、光敏阈值与敲击灵敏度 |
| `set_schedules` | `{"cmd":"set_schedules","schedules":[...]}` | 更新到岗、午饭、下班多时段计划并持久化 |
| `trigger_slot` | `{"cmd":"trigger_slot","slot_id":"morning"}` | 立刻试播指定时段，方便演示 |
| `set_holidays` | `{"cmd":"set_holidays","holidays":{"12-11":"展示日快乐！"}}` | 更新公历节日祝福表并持久化 |
| `checkin` | `{"cmd":"checkin","user":"张工"}` | 触发访客签到播报并增加签到计数 |
| `simulate_offline` | `{"cmd":"simulate_offline","enabled":true,"play":true}` | 模拟断网，立刻播放带采集时间的缓存天气 |
| `sync_time` | `{"cmd":"sync_time","ts":1796806688}` | 远程校准 STM32 硬件 RTC |
| `stop` / `status` / `selftest_mic` | `{"cmd":"stop"}` | 立即静音打断 / 上报全量状态 / MIC 录音回放自检 |

## CMS HTTP REST API

`server/tts_cms_server.py` 暴露以下轻量接口（所有接口均支持 `GET` / `HEAD` 健康探测或 `POST` 下发）：

| 方法与路径 | 说明 |
| :--- | :--- |
| `GET /`（或 `/tts/`） | 返回单文件明亮液态玻璃 Web 控制台 `web/tts_box.html` |
| `GET /api/health` | 返回服务运行状态、`public_url`、各 MQTT Broker 连接详情与时间戳 |
| `GET /api/devices` | 返回已知设备列表与当前 MQTT 连接摘要 |
| `GET /api/state?device_id=tts_box_01` | 返回指定设备最新上报的全量状态、在线耗时与传感器遥测 |
| `GET /api/events?device_id=tts_box_01&limit=30` | 返回指定设备的语音播报/签到事件时间线及下发命令审计 |
| `GET /api/presets` | 返回预设城市坐标列表与常用欢迎词快捷短语 |
| `POST /api/command` | 请求体 `{"device_id":"tts_box_01","payload":{...}}`，转发指令至设备所在 Broker 并入库记录 |
