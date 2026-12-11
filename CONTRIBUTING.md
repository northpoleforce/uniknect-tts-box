# 参与贡献与维护说明

欢迎提 Issue 反馈硬件兼容问题、补充不同载板版本的引脚差异，或者提交 PR 改进固件、后端和网页控制台。

## 本地开发环境

服务端和前端只依赖 Python 3.8+ 标准库。如果要运行串口刷机脚本或单元测试，安装 `requirements.txt` 中的两个宿主机依赖即可：

```bash
pip install -r requirements.txt
```

前端内联 JavaScript 语法检查会用到 Node.js（`node --check`），建议安装 Node 18 或更高版本。

## 代码修改约定

### 1. 保持服务端零第三方依赖

`server/` 下的模块只使用 Python 标准库（`http.server`、`sqlite3`、`socket`、`urllib` 等）。这样无论是本地电脑、树莓派还是刚初始化的 Linux 主机，拷贝文件就能直接启动，减少环境配置和包版本冲突。

### 2. 前端接口坚持使用相对路径

`web/tts_box.html` 的所有接口请求都通过 `apiUrl('api/...')` 发出相对路径请求（例如 `./api/state`、`./api/command`），不要改成以 `/` 开头的绝对路径。这样可以同时兼容本地根路径（`http://127.0.0.1:8089/`）与云端 Nginx 子路径共存部署（`https://example.com/tts/`）。

修改前端模板插入设备返回文本时，统一经过 `esc()` 转义，避免播报文案中的特殊字符破坏页面结构。

### 3. 禁止提交运行期数据与个人敏感信息

`.gitignore` 已经排除了大部分临时产物，提交前仍建议用 `git status` 和 `git diff` 复查一次，避免混入以下内容：

- `*.db`、`*.db-wal`、`*.db-shm`、`*.jsonl` 等本地运行数据库与日志文件
- 真实云服务器 IP、私有域名、SSH 主机别名或私有 MQTT 账号密码
- 任何商业天气服务的私密 API Key 或 TLS 私钥文件

### 4. 提交前运行自检

发起 PR 前请确认以下检查全部通过：

```bash
python3 -m py_compile micropython/tts_box/*.py server/*.py tools/*.py tests/test_tts_box.py
python3 -m pytest -v tests/test_tts_box.py
./scripts/tts_box.sh verify software
```

如果改动了 `web/tts_box.html`，顺手做一次内联脚本语法检查：

```bash
python3 - web/tts_box.html <<'PY'
import re, subprocess, sys
html = open(sys.argv[1], encoding="utf-8").read()
js = "\n".join(s for s in re.findall(r"<script(?:\s[^>]*)?>([\s\S]*?)</script>", html, flags=re.I) if s.strip())
subprocess.run(["node", "--check"], input=js, text=True, check=True)
print("Frontend JS check OK")
PY
```

## 分支与提交信息

- 新功能或问题修复建议从 `main` 切出短分支，例如 `fix/tts-chunk-punctuation` 或 `feat/nfc-checkin`。
- 提交信息直接写明改了什么以及原因，中英文均可，例如 `Add /flash fallback when EC200U UFS free space is below 16KB`。

## 提交 Issue 建议附带的信息

如果是硬件、串口或播报异常，尽量附上下面三项信息，能更快定位原因：

1. 载板版本号（如 QADP-EC200UCNAA-Arduino V1.0 或 V1.1）与 MicroPython 固件版本
2. `S201`、`S501`、`S502`、`J308`、`J202` 的实际拨码与跳线状态
3. 完整的 `./scripts/tts_box.sh monitor` 日志或 `./scripts/tts_box.sh verify all` 输出
