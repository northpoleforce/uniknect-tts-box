# 4G 语音天气与签到播报盒（UniKnect TTS Box）

> **安全风险：**HTTP API 没有内建身份认证，能访问的人可修改播报内容。默认公共 MQTT 使用明文连接，其他人可能读取或伪造消息；设备天气请求默认使用 HTTP，启用 HTTPS 后也会在失败时回退明文。部署前须限制看板访问，并自行配置 MQTT 认证、主题权限和加密通道；不要依赖明文天气数据作安全决策。

用一块 4G Cat.1 开发板做个放在桌面或门口的语音播报盒。插上 5V 电源和 8Ω 小喇叭，不用连 WiFi，也不用外接语音合成芯片，上电十秒左右就能通过 4G 联网校准北京时间、拉取当天天气，并调用 EC200U 模组内置的中文 TTS 引擎，把欢迎词、室外天气、带伞或防风提醒以及板载传感器测到的室内温湿度一起念出来。

在手机或电脑浏览器里打开配套的控制台页面，输入一句新的欢迎词点保存，一两秒后盒子就会打断当前语音并念出新文案，断电重插也不会丢失。路过想再听一遍，轻敲一下外壳即可触发重播；晚上环境变暗，光敏电阻会自动把喇叭切到夜间低音量；即使拔掉 4G 天线断了网，盒子也会读出本地保存的上一次天气，并把采集时间一起报清楚。

硬件基于移远 UniKnect Gen1 Pro（STM32 NUCLEO-F413ZH 主控 + QADP-EC200UCNAA-Arduino 载板），设备端运行 MicroPython，远程控制后端只用 Python 标准库和内置 SQLite，前端为单文件浅色液态玻璃页面，天气接口使用免 Key 的 Open-Meteo 公开气象服务。

## 主要功能

- 原生中文语音合成与安全分句：直接驱动 EC200U-CNAA 模组内置中文 TTS，自动按中文标点把长段文字切为不超过 36 个字符且不超过 110 UTF-8 字节的片段，间隔 180ms 顺序连播，绕开模组单次超 160 字节报错误码 `-3` 的限制，任意时刻都支持打断重播。
- 天气播报与三重容灾：通过 4G 直接请求 Open-Meteo 获取实时气温、湿度、风速、WMO 天气码和当日最高最低温，本地翻译成口语化提醒；遇到海外节点链路抖动时，通过 MQTT 触发后端 HTTPS 中继回推天气；完全断网时播报本地缓存天气并明确念出采集时间。
- 板载传感器与按键联动：AHT20-F（I2C 0x38）同步提供室内温湿度对比；LIS2DH12（I2C 0x19）检测机身轻敲并带 2.5 秒冷却防抖；GL5528 光敏电阻（PC5 / AD5）按 2.45V / 2.15V 滞回切换日间与夜间音量；蓝色按键 SW 短按重播，长按 1.2 秒循环切换天气、签到和综合三种模式。
- 多时段提醒与节日祝福：内置 08:30 到岗、12:00 午饭、18:00 下班三个定时播报时段（当日去重）与 8 个公历节日祝福，支持通过网页随时增改、试播或点“填今天”测试当日祝福。
- 三级自适应本地存储：优先使用载板 TF 卡（`SD:`）；未插卡时检查 EC200U 内置 `UFS` 剩余空间，达到 16KB 即写入 `UFS`；如果 `UFS` 已被其他历史日志占满，自动退到 STM32 本地的 `/flash` 并调用 `os.sync()` 刷盘。
- 网页远程控制台：单文件 `web/tts_box.html` 适配手机与桌面浏览器，后端支持同时连接私有 Mosquitto 与公网 MQTT Broker，可部署在本地电脑，也可通过独立端口与 `/tts/` 子路径挂在已有云服务器上。

## 三种运行方式

按手头条件选择其中一种即可开始：

| 运行方式 | 适用场景 | 需要准备 |
| :--- | :--- | :--- |
| 电脑无硬件仿真 | 先体验网页改词、多时段试播、节日祝福与离线播报逻辑 | 一台安装 Python 3.8+ 的电脑 |
| 接开发板本地运行 | 桌边调试固件、听实体喇叭播报、手机局域网改词 | 开发板套件 + 8Ω 喇叭 + 4G 天线 + 5V/2A 电源 + Micro-USB 数据线 |
| 部署到自有云服务器 | 拔掉 USB 线仅靠充电宝独立摆放，随时通过 HTTPS 远程控制 | 一台公网 Linux 主机（带 Nginx 与 HTTPS 证书） |

## 快速开始

### 1. 没有硬件，先在电脑上跑一遍仿真

服务端和前端只依赖 Python 标准库，克隆仓库后直接执行一条命令即可同时启动 CMS 后端与虚拟播报盒：

```bash
git clone https://github.com/northpoleforce/uniknect-tts-box.git
cd uniknect-tts-box
./scripts/tts_box.sh sim
```

打开浏览器访问 `http://127.0.0.1:8089`，修改欢迎词、切换城市、点“填今天”添加节日或点击模拟断网，终端会实时打印模拟设备生成的语音文案和状态回执。

### 2. 接上开发板，一键刷入并启动

先安装宿主机串口刷机与测试依赖：

```bash
pip install -r requirements.txt
./scripts/tts_box.sh doctor
```

核对载板拨码开关（`S201` 拨到 `DC/USB`、`S501` 拨到 `ESIM` 或已插卡的 `USIM`、`S502` 拨到 `MCU`、`J308` 短接 `1-3`/`2-4`、`J202` 短接），把 8Ω 喇叭接到 `J402`、4G 天线拧紧在 `J101`，用 5V/2A 电源给载板供电，Micro-USB 数据线接 NUCLEO 顶部 `CN1`。

在项目根目录执行：

```bash
./scripts/tts_box.sh up
```

脚本会自动通过 UART Break 复位开发板，清理 `/flash` 残留文件，用 Raw-Paste 流控协议写入 8 个固件模块并软复位启动 `main.py`，随后拉起本地 CMS 后端。默认仅监听 `127.0.0.1:8089`，可在运行脚本的电脑上访问；要让其他设备访问，须先配置身份认证、加密和网络访问控制，再通过 `TTS_CMS_HOST` 指定监听地址。

常用子命令：

```bash
./scripts/tts_box.sh flash            # 仅刷入固件并软复位（刷完可拔 USB 线独立运行）
./scripts/tts_box.sh start            # 仅启动本地 CMS 控制台（默认 8089 端口）
./scripts/tts_box.sh monitor          # 查看开发板串口日志（Ctrl-C 仅退出监视，不停板子）
./scripts/tts_box.sh verify software  # 纯软件与环回 MQTT 自动化验收
./scripts/tts_box.sh verify hardware  # 连接实机跑全套硬件与 4G 自动化验收
./scripts/tts_box.sh verify all       # 软硬件全量验收
```

## 目录结构

```text
uniknect-tts-box/
├── micropython/tts_box/              # STM32 + EC200U 设备端 MicroPython 固件
│   ├── main.py                       # 上电自启入口（预留 1.5s Ctrl-C 调试窗口）
│   ├── tts_config.py                 # 默认参数、MQTT 地址、多时段计划与 8 个节日表
│   ├── tts_clock.py                  # STM32 2000 纪元兼容、HTTP Date 校时与口语时间格式化
│   ├── tts_storage.py                # SD / UFS / /flash 三级存储，防 EOF 阻塞与 UFS 满盘
│   ├── tts_weather.py                # Open-Meteo 解析、WMO 中文翻译、带伞/防风与离线播报文案
│   ├── tts_audio.py                  # EC200U 原生中文 TTS、安全标点分句队列与昼夜音量调节
│   ├── tts_sensors.py                # AHT20、LIS2DH12 敲击滤波、GL5528 滞回、SW 按键与 LED/LCD
│   └── tts_box_app.py                # 主控状态机、4G 注网、多时段去重与 15 类 MQTT 指令处理
├── server/                           # 零第三方依赖远程 CMS 后端与仿真器
│   ├── mqtt_lite.py                  # 纯 Python 标准库 MQTT 3.1.1 客户端
│   ├── tts_cms_core.py               # SQLite 设备状态/事件/命令库与城市、欢迎词预设
│   ├── tts_cms_server.py             # HTTP REST API、多 Broker 双向桥接与 Open-Meteo HTTPS 中继
│   └── simulate_tts_box.py           # 虚拟播报盒仿真器（直接复用设备端 TTSBoxApp）
├── web/
│   └── tts_box.html                  # 明亮苹果液态玻璃风格单文件中文控制台
├── tools/
│   ├── deploy_tts_box.py             # UART Break 复位 + /flash 清理 + Raw-Paste 流控 + os.sync()
│   └── verify_tts_box.py             # 软硬件分阶段自动化验收工具
├── scripts/
│   ├── tts_box.sh                    # 本地刷机、启动、监控、仿真与验收统一入口
│   └── deploy_tts_box_cloud.sh       # 自有 VPS 零冲突 HTTPS 共存部署脚本
├── tests/
│   └── test_tts_box.py               # 8 大类单元测试与真实 TCP MQTT 3.1.1 环回集成测试
└── docs/                             # 分主题工程文档
```

## 实机测试参考

2026-12-09 在一套 STM32 NUCLEO-F413ZH + QADP-EC200UCNAA-Arduino 实机上运行全量验收记录如下：

- 烧录与启动：UART Break 免按键复位耗时 13.4s，Raw-Paste 写入 8 个固件模块共 76,348 字节无误码，全功能开启后 STM32 空闲堆内存剩余 111,744 字节。
- 4G 联网与校时：实测 RSRP -89 dBm、SINR +16.0 dB，经 `HTTP HEAD www.baidu.com` 校准北京时间至 `2026-12-09 16:57:38`。
- 天气与远程控制：4G 直连 Open-Meteo 返回 200 JSON 并缓存 325 字节上海实况（阴天 9.0°C，全天 7.2～9.5°C）；经公网 MQTT 收发 `set_welcome` 改词闭环耗时小于 2 秒；断网模式下正确播报带采集时间的缓存旧天气。
- 传感器读数：AHT20 室内实测 29.0°C / 60.6%RH；LIS2DH12（0x19）在线响应敲击；GL5528 白天灯下测得 1.03V（日间音量 4/5），晚间暗态测得 3.04V（自动切换夜间音量 2/5、TTS 40）。
- 自动化测试：`tests/test_tts_box.py` 8 项单元测试与环回 MQTT 端到端集成测试全部通过。

## 文档导航

| 文档 | 内容说明 |
| :--- | :--- |
| [docs/README.md](docs/README.md) | 全部文档的目录索引与按需查阅路径 |
| [docs/quickstart.md](docs/quickstart.md) | 物料清单（BOM）、硬件接线图、拨码开关核对表、刷机与三种运行方式操作步骤 |
| [docs/architecture.md](docs/architecture.md) | 系统方案框图、主循环流程图、端云交互时序图、关键源码导读、MQTT 指令与 HTTP API 协议 |
| [docs/cloud-deployment.md](docs/cloud-deployment.md) | 在自有 Linux VPS 上部署 HTTPS 共存控制台、双 Broker 监听与日常运维 |
| [docs/troubleshooting.md](docs/troubleshooting.md) | 实机踩过的 6 个底层坑（含 TTS 字节上限阶梯表）与常见报错排查 |
| [docs/project-story.md](docs/project-story.md) | 故事背景、设计取舍、实机采集数据与项目复盘心得 |

## 合规与开源协议

- 开源协议：本项目代码采用 [MIT License](LICENSE)。
- 天气接口：使用免 Key、非商用免费的 Open-Meteo 公开接口（https://open-meteo.com/en/docs），仓库不含任何私密 API Key；如需商用高并发部署，请按服务商条款接入商用套餐并通过本地环境变量注入凭证。
- 语音授权：全部中文语音由 Quectel EC200U-CNAA 模组官方固件内置 TTS 引擎本地合成，未嵌入任何第三方未授权音源；量产商用前请向移远确认对应固件版本的授权范围。
