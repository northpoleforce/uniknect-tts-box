# 更新日志（Changelog）

本项目按时间记录主要功能发布与固件修复。

## v1.1.0（2026-12-11）

### 安全与部署加固

- `server/tts_cms_server.py` 与 `scripts/tts_box.sh` 默认监听收紧为 `127.0.0.1`；移除通配 CORS 响应头，`OPTIONS` 改为 `405`，补充安全响应头、`Content-Type: application/json`、请求体大小上限与 JSON 对象校验。
- `web/tts_box.html` 移除时段计划与节日祝福列表中的动态 `onclick`/`onchange` 拼接，改为 `data-*` 与 `addEventListener` 绑定，阻断存储型 XSS。
- `scripts/deploy_tts_box_cloud.sh` 改为强制显式指定 `extra-broker`（`host:port` 或 `none`），共存代理片段拒绝非 HTTPS 请求。
- 新增 `tests/test_cloud_deploy_safety.py` 与 `tests/test_http_security.py`（含前端 XSS 回归测试），并全量接入 `tools/verify_tts_box.py` 与 GitHub Actions CI。

## v1.0.0（2026-12-11）

首个独立开源版本，覆盖 STM32 + EC200U 设备端固件、零依赖远程 CMS 后端、浅色液态玻璃 Web 控制台、自动化刷机与验收脚本及完整分主题文档。

### 设备端固件（`micropython/tts_box/`）

- 接入 EC200U-CNAA 原生中文 TTS（`quectel.Audio`），实现按标点安全分句（单段不超过 36 字符且不超过 110 UTF-8 字节）、180ms 句间停顿队列、随时打断重播与光敏昼夜音量切换。
- 接入 Open-Meteo 免 Key 公开天气接口，内置完整 WMO 天气码中文口语翻译、降雨带伞与大风防风提醒，以及 CMS HTTPS 中继兜底与离线缓存声明时间戳播报。
- 融合板载三颗传感器与交互外设：AHT20-F（0x38）室内温湿度对照、LIS2DH12（0x19）敲击机身重播与冷却防抖、GL5528（PC5）暗态高电压分压极性校正与 0.30V 滞回判定、蓝键 SW 短按重播与长按 1.2 秒切模式、三色状态 LED 及可选 ST7735 LCD。
- 实现 `SD:` → `UFS:`（检查剩余空间满 16KB）→ `/flash` 三级自适应存储，绕开 `quectel.File.listdir('*')` 返空、追加指针归零与 EOF 多读阻塞问题，并在 UFS 满盘时自动降级。
- 支持 UTC+8 多时段定时播报（默认 08:30 到岗、12:00 午饭、18:00 下班，当日去重）、8 个公历节日祝福表与 15 类 MQTT 远程控制指令。

### 后端与前端（`server/`、`web/`）

- `server/tts_cms_server.py` 与 `server/tts_cms_core.py` 基于 Python 标准库和 SQLite 实现零第三方依赖远程 CMS，支持多 MQTT Broker 并发监听、短时消息去重、`do_HEAD` 健康检查与 Open-Meteo HTTPS 中继。
- `server/simulate_tts_box.py` 复用真实设备端 `TTSBoxApp`，支持无硬件环境完整体验远程改词、多时段试播与断网演示。
- `web/tts_box.html` 采用明亮苹果液态玻璃风格，使用线性 SVG 图标、苹果分段控制器、光敏阈值刻度条与相对路径 `./api/...`，兼容本地根路径与云端 `/tts/` 子路径部署。

### 刷机、云端部署与自动化测试（`tools/`、`scripts/`、`tests/`）

- `tools/deploy_tts_box.py` 实现 ST-LINK / UART Break 免按键自动复位、`/flash` 旧项目残留自动清理、MicroPython Raw-Paste 窗口流控烧录与逐文件 `os.sync()` 刷盘。
- `scripts/tts_box.sh` 收口日常 `up`、`flash`、`start`、`verify`、`monitor`、`sim`、`doctor` 操作；`scripts/deploy_tts_box_cloud.sh` 支持在自有 VPS 上以独立端口和 `/tts/` Nginx 共存片段部署，不干扰同机其他站点。
- `tests/test_tts_box.py` 覆盖时钟、天气、TTS 分句、传感器滤波、存储降级、完整状态机、CMS HTTP API 及真实 TCP MQTT 3.1.1 环回 Broker 端到端集成测试，并接入 GitHub Actions CI。
