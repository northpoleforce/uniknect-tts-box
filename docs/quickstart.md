# 硬件清单、接线与快速上手

本文整理了完整物料清单、载板叠插接线图、拨码开关核对表，以及从环境体检到刷机运行的全部实操步骤。

## 物料清单（BOM）

| 序号 | 物料名称 | 型号 / 规格 | 数量 | 是否必需 | 准备说明 |
| :---: | :--- | :--- | :---: | :---: | :--- |
| 1 | 移远 4G 物联网载板 | UniKnect Gen1 Pro（QADP-EC200UCNAA-Arduino） | 1 块 | 必需 | 自带 EC200U 模组、音频功放、eSIM、AHT20、LIS2DH12、GL5528 和 TF 卡槽 |
| 2 | 主控开发板 | STM32 NUCLEO-F413ZH（MicroPython 1.27 固件） | 1 块 | 必需 | 与载板通过 Arduino 排针垂直对插 |
| 3 | 外接小喇叭 | 8Ω / 1W～2W 腔体喇叭（配 2Pin 线） | 1 个 | 必需 | 接载板 J402（SPK+ / SPK-），带小音腔的喇叭在门口嘈杂环境里声音更清楚 |
| 4 | 4G LTE 主天线 | 4G 全频段胶棒或 FPC 天线（SMA 公头，内螺内针） | 1 根 | 必需 | 拧在 J101（MAIN ANT），不要不接天线直接上电发射 |
| 5 | 5V 独立电源 | 5V / ≥2A 电源适配器或充电宝 + Type-C/DC 线 | 1 套 | 必需 | 4G 发射加喇叭播报时瞬间电流接近 2A，不要只靠电脑 USB 给载板供电，也严禁接 9V/12V 电源 |
| 6 | Micro-USB 数据线 | 带数据传输功能的 Micro-USB 线 | 1 根 | 必需 | 接 STM32 顶部 CN1（ST-LINK 口）用于刷代码和看日志；刷完固件后可拔掉独立运行 |
| 7 | 4G 流量卡 | 载板内置 eSIM 或普通 4G Nano SIM 卡 | 1 张 | 必需 | 默认用内置 eSIM（S501 拨到 ESIM）；改插自己卡时拨到 USIM 并重新上电 |
| 8 | 桌面外壳或工位牌 | 亚克力盒或 3D 打印外壳 | 1 个 | 推荐 | 给喇叭开出音孔、给光敏电阻留透光窗，方便遮光测降音和轻敲机身 |
| 9 | MicroSD（TF）卡 | 8GB～32GB，FAT32 格式 | 1 张 | 可选 | 插在 SD1 卡槽扩大存储容量；不插卡时程序自动降级到 UFS 或 /flash |
| 10 | 无源 GNSS 天线 | GPS+北斗双模无源 SMA 天线 | 1 根 | 可选 | 仅在打开 `ENABLE_GNSS` 自动获取本地经纬度时需要，接 J102 |
| 11 | 1.8 寸 TFT LCD 屏 | ST7735 Arduino Shield（160×128） | 1 块 | 可选 | 仅建议在 V1.1 载板上使用，默认关闭不影响语音播报 |

## 硬件接线图

把 QADP 载板对准 Arduino 排针垂直插紧到 STM32 NUCLEO-F413ZH 主板上，再连接天线、喇叭和 5V 电源。

```mermaid
flowchart LR
    PWR["5V / 2A 独立电源或充电宝<br/>4.5V 至 5.5V"] -->|"Type-C / DC"| J403["载板供电口 J403 / J201<br/>S201 拨向 DC/USB"]
    SPK["8Ω 1W~2W 小喇叭"] -->|"2Pin 接 SPK+/SPK-"| J402["载板音频口 J402"]
    ANT1["4G LTE 主天线<br/>SMA 公头"] -->|"拧紧"| J101["J101 MAIN ANT<br/>勿接 J102"]
    TF["FAT32 TF 卡（可选）"] -.-> SD1["SD1 卡槽"]

    subgraph STACK["垂直叠插组装"]
        direction TB
        L3["顶层（可选，仅 V1.1）：1.8 寸 ST7735 LCD"]
        L2["中层：QADP-EC200UCNAA-Arduino 载板"]
        L1["底层：STM32 NUCLEO-F413ZH 主控板"]
        L3 -.->|"SPI1 与 PF12 / PD14"| L2
        L2 <-->|"USART6 + I2C1 + ADC(PC5)"| L1
    end

    J403 --> L2
    J402 --> L2
    J101 --> L2
    SD1 -.-> L2
    PC["电脑（刷固件 / 看日志 / 本地控制台）"] <-->|"Micro-USB（/dev/ttyACM0）<br/>刷完可拔掉"| CN1["STM32 ST-LINK CN1"]
    CN1 --> L1
```

## 上电前拨码与跳线核对

首次上电遇到的大多数问题都来自载板拨码开关位置不对。通电前按下面这张表逐项核对一遍：

| 丝印编号 | 位置 | 正确设置 | 说明 |
| :---: | :--- | :--- | :--- |
| S201 | 载板电源切换 | 拨至 DC / USB 侧 | 启用独立 5V/2A 供电；拨到 ARDU 会导致 4G 发射或喇叭响起时供电不足重启 |
| S501 | 载板 SIM 切换 | 默认 ESIM；插实体卡拨 USIM | 拨动后必须重新上电才能重新识卡 |
| S502 | 传感器总线归属 | 拨至 MCU（或 ARDU）侧 | 把 I2C 交给 STM32；拨错会导致温湿度读数为 None 且敲击无反应 |
| J308 | 串口跳线帽 | 短接 1-3 和 2-4 | 接通 EC200U 主串口到 Arduino D0/D1（STM32 USART6） |
| J202 | 自动开机跳线 | 短接 | 上电自动启动 EC200U；不短接则每次都要手动长按 S204（PWRKEY）两秒 |
| JP3 | NUCLEO 供电跳线 | 默认短接 3-4（U5V） | 由 CN1 ST-LINK 口给 STM32 供电 |

核心引脚与指示灯对应关系：

| 器件 / 接口 | STM32 引脚 | 用途 | 注意事项 |
| :--- | :--- | :--- | :--- |
| J402（SPK+/SPK-） | EC200U 功放输出 | 驱动 8Ω 喇叭 | 线插紧，避免两根线碰在一起短路 |
| D0 / D1（USART6） | PG9 / PG14 | 底层连接 EC200U 模组 | 由 MicroPython 底层驱动托管，业务代码不要占用 |
| D14 / D15（I2C1） | PB9 / PB8 | AHT20（0x38）与 LIS2DH12（0x19） | 板载 LIS2DH12 地址固定为 0x19，不是常见的 0x18 |
| A5（ADC） | PC5 | GL5528（R316）光敏分压采集 | 光敏接在分压下臂，环境越暗电压越高 |
| LED_GREEN / BLUE / RED | PB0 / PB7 / PB14 | 状态指示 | 绿灯表示在线，蓝灯在播报语音时点亮，红灯在断网或模拟断网时常亮 |
| 蓝色按键 SW（B1） | PC13 | 重播与切换模式 | 短按（小于 1.2 秒）打断并重播；长按（1.2 秒及以上）循环切换天气、签到、综合模式 |
| D8 / D10（SPI1） | PF12 / PD14 | 可选 1.8 寸 ST7735 屏幕 | V1.0 旧载板的 D10 接在模组复位脚上，刷屏会误复位 EC200U，V1.1 已改到 D9；代码默认关闭屏幕 |

## 环境准备与一键启动

### 1. 安装宿主机依赖并做环境体检

后端服务和 Web 页面只用 Python 3.8+ 标准库。如果要在本地给板子刷固件或跑测试，安装 `requirements.txt`：

```bash
pip install -r requirements.txt
./scripts/tts_box.sh doctor
```

Linux 下如果提示 `/dev/ttyACM0` 没有读写权限，执行一次 ACL 授权（或将当前用户加入 `dialout` 组后重新登录）：

```bash
sudo setfacl -m u:$USER:rw /dev/ttyACM0
```

### 2. 方式 A：接开发板一键刷入并拉起本地控制台

```bash
./scripts/tts_box.sh up
```

命令会按顺序完成三步：
1. 自动通过 ST-LINK 或 UART Break 复位开发板，空间不足时清理 `/flash` 中其他旧项目残留文件；
2. 使用 MicroPython Raw-Paste 流控协议写入 8 个核心固件模块并 `os.sync()` 刷盘，随后软复位让 `main.py` 自动联网播报；
3. 启动本地 CMS 控制台（默认仅监听 `127.0.0.1:8089`），在运行脚本的电脑打开 `http://127.0.0.1:8089`。如需其他设备访问，先配置身份认证、加密和网络访问控制，再通过 `TTS_CMS_HOST` 指定监听地址；单纯开放局域网地址不能保护接口。

如需按场景拆分执行：

```bash
./scripts/tts_box.sh flash     # 仅刷入固件并自启，刷完可拔掉 USB 线仅靠 5V 充电宝运行
./scripts/tts_box.sh start     # 仅启动本地 CMS 后端
./scripts/tts_box.sh monitor   # 查看开发板串口实时日志（Ctrl-C 仅退出监视，不中断板子）
```

如需自定义串口、端口或 MQTT Broker，可以通过环境变量覆盖：

```bash
TTS_PORT=/dev/ttyACM0 TTS_CMS_PORT=8089 TTS_MQTT_BROKER=broker.emqx.io ./scripts/tts_box.sh up
```

### 3. 方式 B：没有硬件时的电脑仿真运行

```bash
./scripts/tts_box.sh sim
```

这条命令会同时启动本地 CMS 后端和虚拟播报盒仿真器（`server/simulate_tts_box.py`，直接复用设备端 `TTSBoxApp`）。浏览器打开 `http://127.0.0.1:8089` 即可体验欢迎词修改、临时插播、城市切换、多时段试播、当日节日祝福与模拟断网。

### 4. 自动化验收与实体交互核对

运行自动化验收脚本检查软硬件链路：

```bash
./scripts/tts_box.sh verify software   # 纯软件检查 + pytest + CMS API + MQTT 连通性
./scripts/tts_box.sh verify hardware   # 实机传感器、TTS、4G 注网校时、MQTT 改词与断网缓存核验
./scripts/tts_box.sh verify all        # 全量验收
```

实体硬件通电运行后，可以逐项体验六处现场交互：

1. 按一下 NUCLEO 黑色 `RESET` 键模拟冷启动，等待 8～12 秒听自动联网播报欢迎词、室外天气和室内温湿度。
2. 短按蓝色 `SW` 键（小于 1 秒），打断当前语音并立即重播。
3. 长按蓝色 `SW` 键约 1.5 秒松开，听模式切换提示音（天气、签到、综合循环切换），断电重启后仍保持所选模式。
4. 用指节轻敲外壳一下，触发 LIS2DH12 敲击重播（2.5 秒防抖冷却）。
5. 用手指盖住载板光敏电阻 `R316`（GL5528）等待两秒，再短按 `SW` 听音量变为夜间柔和档（2/5）；移开手指后恢复日间音量（4/5）。
6. 对着板载 AHT20 轻哈一口气，再短按 `SW` 重播，观察播报中的室内温湿度数值实时上升。
