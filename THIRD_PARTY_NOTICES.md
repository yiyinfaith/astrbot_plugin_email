# Third-Party Notices & Attribution

本插件（`astrbot_plugin_email` / Agent 邮件中心）在设计与实现中参考、重构或依赖了以下开源项目与第三方库，在此一并致谢并列出其许可信息。

## 1. 上游功能架构与协议实现参考

- **Project**: `astrbot_plugin_email_assistant` (v3.0.0)
- **Author**: Eco404 (`econeco`)
- **Repository**: <https://github.com/Eco404/astrbot_plugin_email_assistant>
- **License Notice**: 截至 2026-12-07 核查，上游仓库未包含显式开源许可证文件（如 `LICENSE`）。本仓库基于其多邮箱 IMAP/SMTP、账户级代理、本地 SQLite 索引、受控附件存储与安全草稿工作流的设计思路进行了全面模块化重构、AstrBot v4.30+ 规范迁移、界面重制与功能裁剪（移除了总结与翻译模块及前端第三方 Markdown/HTML 渲染依赖）。若上游作者补充许可声明或提出署名/授权要求，本仓库将第一时间配合更新。

## 2. Python 运行时依赖

### PySocks

- **Project**: <https://github.com/Anorov/PySocks>
- **Version Requirement**: `PySocks>=1.7.1,<2`
- **License**: BSD-3-Clause
- **Usage**: 为每个邮箱账户建立独立的 HTTP CONNECT / SOCKS4 / SOCKS5 代理隧道连接（单连接级别，不全局修改 Python `socket`）。

## 3. 前端资源说明

- 本插件 WebUI（`views/dashboard/`）使用原生 HTML / CSS / ES Modules 实现，**未内置**任何第三方前端库或 CDN 脚本（原上游用于总结/翻译展示的 `markdown-it` 与 `DOMPurify` 已随该功能一并移除）。
