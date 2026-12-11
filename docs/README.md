# 文档目录

项目文档按主题拆分在 `docs/` 下，各篇职责独立，方便按需查阅和后续维护。

| 文档 | 适合查看的场景 |
| :--- | :--- |
| [quickstart.md](quickstart.md) | 采购与核对物料（BOM）、查看硬件接线图与拨码开关、本地刷入固件或启动无硬件仿真 |
| [architecture.md](architecture.md) | 理解端云整体架构、主循环与端云时序流程、阅读 4 段关键源码，或对接 MQTT 指令与 HTTP API |
| [cloud-deployment.md](cloud-deployment.md) | 把 Web 控制台部署到自己的 Linux 云服务器，配置 HTTPS 与多项目共存路由 |
| [troubleshooting.md](troubleshooting.md) | 查阅真机联调踩过的 6 个底层硬件/固件坑，以及无声、串口权限、MQTT 不通等常见问题排查 |
| [project-story.md](project-story.md) | 了解立项背景、技术路线取舍过程、2026-12-09 真机实测数据记录与复盘心得 |

如果刚克隆完仓库想先跑起来看看效果，可以先看根目录 [README.md](../README.md) 或直接跳到 [quickstart.md](quickstart.md)。准备二次开发或提 PR 前，请顺手翻一下 [CONTRIBUTING.md](../CONTRIBUTING.md)。
