# 云服务器 HTTPS 共存部署指南

本文说明如何把 TTS 播报盒的远程 CMS 后端与明亮液态玻璃 Web 控制台部署到自己的 Linux 云服务器，并在不干扰同机已有 Web 服务的前提下通过 Nginx 提供 HTTPS 访问。

## 部署架构与隔离策略

为了让多个物联网演示面板可以在同一台 VPS 上长期共存、互不抢占端口或路径，云端采用以下隔离布局：

- 独立安装目录：`/opt/quectel-tts-box/`（代码与 SQLite 数据文件 `/opt/quectel-tts-box/data/tts_cms.db` 均在此目录下）。
- 独立本地端口：`127.0.0.1:8089`（仅监听环回地址，由 Nginx 统一对外暴露 HTTPS，不裸露明文端口）。
- 独立 `systemd` 服务：`quectel-tts-box.service`，开机自启、异常退出 3 秒自动拉起。
- 独立 Nginx 路由片段：`/etc/nginx/snippets/quectel-coexist-tts.conf`，挂载到 `https://<你的域名>/tts/`（访问 `/tts` 自动 301 跳转至 `/tts/`）。由于 `web/tts_box.html` 全程使用相对路径 `./api/...`，子路径部署零改动直接生效。
- 双 MQTT Broker 并发监听：云端默认同时连接本机私有 Mosquitto（`127.0.0.1:1883`）与公网 `broker.emqx.io:1883`。这样无论开发板里配置的是你自己的私有 Broker 还是默认公网 EMQX，页面都能立刻接通并控制设备。

## 前置条件

1. 一台公网 Linux 主机（推荐 Debian 12/13 或 Ubuntu 22.04/24.04），已配置免密 SSH 登录。
2. 主机上已安装 `python3`、`nginx` 和 HTTPS 证书（可用 Let's Encrypt `certbot` 配合自有域名或 `sslip.io` 签发），如需私有 MQTT 可安装 `mosquitto`。
3. 在 Nginx 的 `443 ssl` 主 `server {}` 块中添加一行共存片段引入：

```nginx
include /etc/nginx/snippets/quectel-coexist-*.conf;
```

## 一键部署与热更新

项目提供了 `scripts/deploy_tts_box_cloud.sh`，执行前会自动在本地做 Python 与前端 JS 语法检查，随后通过 `rsync` 增量同步文件、检查目标端口占用、写入 systemd 与 Nginx 片段（`nginx -t` 校验失败会自动回滚）、平滑重载并执行公网 HTTPS 验活：

```bash
# 基本用法：<ssh-host> <https-domain> [extra-broker]
./scripts/deploy_tts_box_cloud.sh my-vps tts.example.com

# 若使用 sslip.io 域名示例（以 RFC 5737 示例地址演示）
./scripts/deploy_tts_box_cloud.sh root@203.0.113.10 203-0-113-10.sslip.io broker.emqx.io:1883

# 若仅使用云端本机私有 Mosquitto、不连公网 EMQX，第三个参数传 none
./scripts/deploy_tts_box_cloud.sh my-vps tts.example.com none
```

也支持通过环境变量传参：

```bash
TTS_SSH_HOST=my-vps TTS_HTTPS_DOMAIN=tts.example.com ./scripts/deploy_tts_box_cloud.sh
```

部署完成后，终端会输出页面 `HTTP/2 200` 响应头以及 `/tts/api/health` 返回的各 Broker 连接状态。

## 手动配置参考

如果你的服务器 Nginx 结构不同，或者想把控制台挂在独立二级域名根路径下，可以直接参考以下配置。

### systemd 单元（`/etc/systemd/system/quectel-tts-box.service`）

```ini
[Unit]
Description=UniKnect TTS Weather & Check-in Box Backend & Web Console
After=network-online.target mosquitto.service
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory=/opt/quectel-tts-box/server
ExecStart=/usr/bin/python3 -u /opt/quectel-tts-box/server/tts_cms_server.py \
  --host 127.0.0.1 --port 8089 \
  --broker 127.0.0.1 --mqtt-port 1883 \
  --extra-broker broker.emqx.io:1883 \
  --db /opt/quectel-tts-box/data/tts_cms.db \
  --public-url https://tts.example.com/tts/
Restart=always
RestartSec=3
StandardOutput=journal
StandardError=journal

[Install]
WantedBy=multi-user.target
```

### Nginx 共存片段（`/etc/nginx/snippets/quectel-coexist-tts.conf`）

```nginx
location = /tts {
    return 301 https://$host/tts/;
}

location ^~ /tts/ {
    proxy_pass http://127.0.0.1:8089/;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_read_timeout 60s;
}
```

## 日常运维与验活命令

```bash
# 查看服务状态与实时日志
ssh my-vps "systemctl status quectel-tts-box nginx --no-pager"
ssh my-vps "journalctl -u quectel-tts-box -n 50 -f"

# 外部检查 HTTPS 入口、自动跳转与 API 健康度
curl -fsSI https://tts.example.com/tts | head -n 5
curl -fsSI https://tts.example.com/tts/ | head -n 5
curl -fsS  https://tts.example.com/tts/api/health

# 如需切换开发板直连自有私有 Mosquitto，修改 micropython/tts_box/tts_config.py 中的 MQTT_BROKER 后重刷即可
```

长期放到公司前台或公共空间使用时，建议给私有 Mosquitto 开启用户名密码认证，并在 Nginx 的 `/tts/` 路由上加一层 `auth_basic` 简单口令，防止陌生人随意修改播报内容。
