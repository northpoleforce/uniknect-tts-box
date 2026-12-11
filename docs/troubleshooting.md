# 实机排坑记录与故障排查

本文先记录真机联调过程中实际定位并修复的 6 个硬件与固件底层问题，后面附一份日常排查速查表。

## 实机踩过的 6 个底层问题

### 1. 长句中文播报直接抛出 `TTS play failed: -3`

刚调通 `quectel.Audio` 时，短句“欢迎打卡”能正常出声，但把欢迎词、天气和室内温湿度拼成六十多个汉字一次性送给 `tts_play()`，模组直接返回错误码 `-3`。在真机上做阶梯边界实测，结果如下：

| 汉字数 | UTF-8 字节数 | EC200U `tts_play()` 实机表现 |
| :---: | :---: | :--- |
| 15 字 | 45 B | 正常发声，回调 `Audio.TTS_END (2)` |
| 25 字 | 75 B | 正常发声，回调 `Audio.TTS_END (2)` |
| 35 字 | 105 B | 正常发声，回调 `Audio.TTS_END (2)` |
| 45 字 | 135 B | 正常发声，回调 `Audio.TTS_END (2)` |
| 60 字 | 180 B | 抛出 `TTS play failed: -3` |
| 66 字 | 198 B | 抛出 `TTS play failed: -3` 或超时静默 |

定位到单次文本缓冲区上限在 160 字节左右后，`micropython/tts_box/tts_audio.py` 将分片上限控制在 36 字符且 110 字节以内，收到 `TTS_END` 回调后停顿 180ms 再播放下一段，此后长文本连播未再报错。

### 2. 光敏电阻白天降音量，分压极性接在电路下臂

最初假设环境越亮 ADC 电压越高，实际白天开灯测试却停在夜间低音量。查 `QADP-EC200UCNAA-Arduino Sch V1.1.pdf` 第 3 页原理图，电路为 `GND - R316(GL5528) - AD5(PC5) - R315(10K) - VDD_3V3`。光敏电阻位于下臂，光线越暗阻值越大，AD5 电压越高。真机实测白天室内灯下 1.03V，晚间暗环境 3.04V。代码中将 `ldr_high_is_dark` 默认设为 `True` 并配上 `2.45V / 2.15V` 滞回阈值，解决了误切换。

### 3. `quectel.File` 三个底层行为差异与 UFS 满盘

在 EC200U 模组侧做配置和天气缓存持久化时，连续遇到四个问题：

1. 写入 1596 字节的 `tts_cfg.json` 后调用 `File.listdir('*')` 仍返回空列表。
2. 以 `'a'` 模式追加写日志时，文件指针默认停在 0，不手动 `seek` 会覆盖开头内容。
3. 在文件精确 EOF 处再次调用 `f.read(512)`，底层 `AT+QFREAD` 会阻塞卡死整个 REPL。
4. 同块板卡如果先前运行过其他采集程序，留下的历史日志可能把 UFS 剩余空间挤到 0～508 字节，写入新配置时直接报 `OSError: [Errno 5] EIO`。

`micropython/tts_box/tts_storage.py` 已将四项全部修复：用直接 `open('r')` 判存；追加前强制 `seek(0, SEEK_END)`；读文件前先 `seek` 到尾部 `tell()` 拿到精确长度，绝不在 EOF 多读；初始化时调用 `File.statvfs("UFS")`，剩余不足 16KB 自动降级写入 STM32 本地 `/flash`（并调用 `os.sync()` 刷盘），同时保留 UFS 原有文件不被误删。

### 4. 国内 4G 直连海外 Open-Meteo 偶发断连，HTTPS 握手报错

国内 4G 卡直连 `http://api.open-meteo.com` 大多数时候 1～2 秒返回 200 JSON，但国际出口拥堵时偶发 `BadStatusLine: []`。切到 HTTPS 时，当前 EC200U 固件 TLS 栈在 2026 年 Let's Encrypt YR1 ECDSA 证书链上会报 `OSError(1,)`。方案调整为“4G 明文 HTTP 重试直连 + CMS 后端 HTTPS 天气中继（经 MQTT 下发 `push_weather`）+ 本地离线缓存兜底”，三条路径互为补充。

### 5. 普通串口传几十 KB 固件丢字节，硬复位后 `/flash` 回滚

STM32 `USART3` 没有硬件流控，写 `/flash` 页时会短暂关中断，普通 Raw REPL 连续传 60KB 以上源码极易丢字节错位。`tools/deploy_tts_box.py` 改用 MicroPython 官方 Raw-Paste 窗口流控协议（`\x05A\x01`，且将初始窗口额度 `win_rem` 设为 `0` 等待设备发来首个 `\x01` 授权），同时在每个文件写完后调用 `os.sync()`，彻底避免了硬复位导致 FAT 缓存未落盘回滚的问题。

### 6. STM32 纪元差 30 年与二进制 UDP NTP 报错

STM32 MicroPython 的 `time.time()` 从 `2000-01-01` 起算，比标准 Unix 时间少 946,684,800 秒；且 UniKnect 固件的 `usocket.recv()` 会把收到的数据尝试做 UTF-8 解码，二进制 UDP NTP 包会触发 `UnicodeError`。`micropython/tts_box/tts_clock.py` 改用纯文本 `HTTP HEAD www.baidu.com` 解析 `Date:` 响应头校准 RTC，并在加载时自动检测 `time.gmtime(0)[0] == 2000` 统一补齐偏移。

## 常见问题排查表

| 现象 | 常见原因 | 处理方式 |
| :--- | :--- | :--- |
| 喇叭完全无声或声音偏小 | `J402` 喇叭未接牢、`S201` 拨错供电不足，或光敏被遮挡进入了夜间音量 2/5 | 检查 `J402` 接线与 5V/2A 供电；确认 `S201=DC/USB`；打开 Web 控制台看当前光敏状态，把日间音量调到 4/5 或 5/5 试听 |
| `Permission denied: '/dev/ttyACM0'` | 当前用户缺少串口设备读写权限 | 执行 `sudo setfacl -m u:$USER:rw /dev/ttyACM0` 或加入 `dialout` 组重新登录 |
| 刷固件提示等待复位或空间不足 | 板子上正运行旧项目循环，或 `/flash` 被其他项目文件占满 | 直接跑 `./scripts/tts_box.sh flash`，脚本自带 UART Break 自动复位与 `/flash` 空间清理；若遇极端死锁，轻按一次 NUCLEO 黑色 `RESET` 键即可自动接管 |
| 敲击机身不灵敏或放桌上易误触 | 外壳材质或桌面缓冲不同 | 在控制台或通过 MQTT 下发 `{"cmd":"set_audio","tap_threshold":2.2}`，数值越小越灵敏，越大越防误触（默认 `2.8`） |
| 室内温湿度显示 `None` 且敲击无反应 | `S502` 传感器总线开关拨错 | 断电将 `S502` 拨至 `MCU`（或 `ARDU`）侧后重新上电 |
| 本地启动控制台显示 `MQTT 未连接`，但开发板 4G 在线 | 宿主机所在办公网防火墙或透明代理拦截了出站 TCP 1883 端口 | 放行 `broker.emqx.io:1883` 直连，切换手机热点，或直接打开已部署到公网云服务器的 HTTPS 控制台 |
| 室外天气显示暂无 | 国内 4G 偶发海外链路丢包，且当时没有 CMS 后端在线协助中继 | 启动本地或云端 CMS 后端，设备会自动触发 `weather_req` 由后端经 HTTPS 代拉回推 |
