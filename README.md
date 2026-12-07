# Agent 邮件中心 (`astrbot_plugin_email`)

<p align="center"><img src="https://raw.githubusercontent.com/yiyinfaith/astrbot_plugin_email/main/logo.png" alt="Agent Mail Center Logo" width="160" height="160" /></p>

面向 **AstrBot v4.30+** 的个人多邮箱工作台：**Agent（LLM 工具）能安全检索、阅读、下载附件并经二次确认后起草发信，人也能在插件 WebUI 邮件中心直接收发邮件、回复/转发、管理附件与多邮箱文件夹**。

## 核心能力

- **多邮箱 IMAP / SMTP 工作台**：支持 SSL / STARTTLS、授权码或 Gmail / Outlook **OAuth2** 登录、按账户独立开关收信/查询/发送/整理权限，以及账户级 HTTP CONNECT / SOCKS4 / SOCKS5 代理。
- **长连接监听，少登录**：每个账户保持一条已登录的 IMAP 连接——支持 IDLE 时等服务器推送（新邮件几乎即时到达），不支持时（如 163）在同一连接上轻量查询变化；只在有变化时和每 15 分钟兜底时重新登录检查，大幅减少登录次数与“异地登录”提醒。
- **本地 SQLite 索引与缓存**：自动渐进同步邮件头、已读状态与历史回填，跨文件夹按需缓存正文与受控附件（独立容量配额与保留天数），云端删除/移动核对；主题、发件人与已缓存正文均可搜索。
- **新邮件自动监控与通知**：支持三种模式——`title` 仅发标题、`llm` 结合当前会话人格调用 `llm_generate` 转述（可选写入官方对话历史）、`cron` 创建一次性官方主动 Agent 任务转述；一次到达多封时合并为一条摘要。
- **Agent 安全写信工作流**：私聊内支持读取邮件、列/下附件、引用聊天文件或图片起草新邮件/线程回复；创建草稿后必须由用户在下一条真实私聊消息中输入一次性确认码才会发送。
- **AstrBot 风格 WebUI 邮件中心**：独立插件页面（`插件 → Agent 邮件中心 → 邮件中心`，地址 `/#/plugin-view/astrbot_plugin_email/dashboard`），文件夹、邮件列表、正文三栏布局并适配手机端、亮/暗主题同步；未读标记与筛选、标为已读/未读、HTML 邮件安全排版视图（远程图片默认拦截）、删除 / 标记垃圾邮件、列表每分钟自动刷新、写新邮件/回复/转发与草稿自动保存、附件拖拽上传与下载、文件夹整理、Agent 草稿审核以及一键测试 IMAP/SMTP 连通性。

## 快速开始

1. 安装插件（要求 AstrBot `>=4.30.0,<5`），进入 **AstrBot WebUI → 插件 → Agent 邮件中心 → 配置**。
2. 在 **邮箱账户 (`mail_accounts`)** 中新增一个或多个账户，填写：
   - `account_id`：稳定且唯一的英文标识（如 `personal_mail`）；
   - `owner_user_id`：绑定的私聊用户 ID（OneBot 填 QQ 号，误粘贴完整私聊 UMO 时自动提取）；
   - `target_platform`：目标消息平台名或实例 ID（如 `aiocqhttp`、`telegram`、`discord`、`lark`）；
   - `email`、`username`、`password`（请使用邮箱服务商签发的**应用密码或授权码**，不要填网页登录密码；Gmail / Outlook 也可改用 OAuth2，见下文）；
   - IMAP / SMTP 主机、端口与安全模式。
3. 保存配置后，打开 **插件 → Agent 邮件中心 → 邮件中心 → 账户概览** 点击 **测试连接** 验证登录，或在私聊发送 `邮箱列表` 查看可用邮箱。

### 常见邮箱服务器参考

| 服务商 | IMAP (SSL) | SMTP (SSL) | SMTP (STARTTLS) |
| --- | --- | --- | --- |
| QQ 邮箱 | `imap.qq.com:993` | `smtp.qq.com:465` | `smtp.qq.com:587` |
| Gmail | `imap.gmail.com:993` | `smtp.gmail.com:465` | `smtp.gmail.com:587` |
| Outlook / Microsoft 365 | `outlook.office365.com:993` | — | `smtp.office365.com:587` |

> 账户级代理填写 `proxy_host` 时只填主机名或 IP（如 `127.0.0.1`），不要带 `http://` 或 `socks5://` 前缀。

### Gmail / Outlook 使用 OAuth2

Outlook.com 已不再接受授权码登录，Gmail 也可以不开两步验证应用密码，改用 OAuth2：

1. 申请 OAuth 客户端：
   - **Google**：在 Google Cloud Console 启用 Gmail API，创建类型为“桌面应用”的 OAuth 客户端，记下客户端 ID 与密钥。
   - **Microsoft**：在 Azure 门户“应用注册”中新建应用，平台选“移动和桌面应用程序”，重定向 URI 填 `http://localhost`，API 权限添加 `IMAP.AccessAsUser.All`、`SMTP.Send` 与 `offline_access`。
2. 账户配置中把 **登录方式 (`auth_type`)** 改为 `oauth2_google` 或 `oauth2_microsoft`，填写 `oauth_client_id`（Google 还需 `oauth_client_secret`），`password` 留空，保存。
3. 打开邮件中心 **账户概览**，点击该账户的 **OAuth 授权**，在新标签页登录并同意；浏览器跳转到 `http://localhost/?code=…` 后（页面打不开属于正常现象），把地址栏网址粘回弹窗并点击 **完成授权**。

刷新令牌保存在插件数据目录的 `oauth_tokens.json`（权限 600），访问令牌过期时自动续期，可随时在账户概览中撤销授权。

## 私聊指令

所有指令均限私聊执行，均为独立中文指令（无指令组）：

| 指令 | 说明 |
| --- | --- |
| `邮箱帮助` | 查看指令说明 |
| `邮箱列表` | 列出当前可用邮箱账户、运行状态与索引数 |
| `查看邮箱 <邮箱名或ID> [YYYY-MM-DD]` | 查看指定邮箱中的近期邮件（唯一邮箱时可省略邮箱名） |
| `查看邮件 <UID>` 或 `查看邮件 <邮箱名或ID> <UID>` | 查看指定邮件的详细正文与附件信息 |

示例：

```text
邮箱列表
查看邮箱 工作邮箱
查看邮箱 工作邮箱 2026-12-01
查看邮件 1288
查看邮件 工作邮箱 1288
```

## Agent 函数工具

插件在真实用户私聊中按权限动态提供精简的通用工具（非私聊或定时任务等合成事件自动移除）：

| 工具名 | 说明 |
| --- | --- |
| `read_email` | 统一只读查询：`action` 支持 `accounts`（列邮箱）、`list`（列最近邮件，带 `keyword` 时按主题/发件人/已缓存正文搜索并返回命中片段，结果含未读标记）、`latest`（读最新正文）、`read`（按 UID 读正文）、`attachments`（附件清单）、`download_attachment`（下载附件至私聊） |
| `send_email` | 统一写信与确认流（需开启 `llm_mail_write_enabled`）：`action` 支持 `draft`（起草新邮件）、`reply`（起草线程回复）、`confirm`（核验确认码并发送）、`cancel`（取消未发送草稿） |

**安全草稿规则**：Agent 调用 `send_email` 的 `draft` / `reply` 只会写入本地 `pending_review` 草稿，返回收件人、主题、正文、附件明细及一次性确认指令（如 `确认发送 ABCD-2345`）。用户须在**下一条独立私聊消息**原样发送确认指令，或在 WebUI 邮件中心人工审核通过后才能发送；编辑草稿会使旧确认码立即失效。

## 通知与转述配置说明

**通用与权限设置 (`general_settings`)** 中的 **邮箱长连接监听 (`imap_idle_enabled`)** 默认开启：服务器支持 IDLE 时等待推送，不支持时按 **自动检查间隔 (`poll_interval_seconds`)** 在已登录的连接上查询变化；只有发现变化或每 15 分钟兜底时才重新登录收信。关闭后每个检查间隔都会重新登录。账户概览中的“收信方式”会显示当前监听状态。

在 **新邮件通知与转述 (`notification_settings`)** 中：

- **通知模式 (`notification_mode`)**：
  - `title`：不调用 LLM，仅发送新邮件标题与 UID；
  - `llm`：加载当前会话生效人格，通过 AstrBot `llm_generate` 生成简短转述；
  - `cron`：调用 AstrBot 官方定时任务安排一次性主动 Agent 任务进行转述。
- **合并通知阈值 (`notification_merge_threshold`)**：同一账户一次检查到的新邮件达到该数量（默认 3）时合并为一条摘要通知，`llm` / `cron` 模式也只转述一次；填 `0` 表示从不合并。
- **官方历史用户占位内容 (`official_history_placeholder`)** 与 **邮件转述提示词 (`narration_prompt`)**：均已将内置默认文本直接展示在配置表单中，可直接修改；留空时会自动回退到内置默认文本；`official_history_placeholder` 仅填写 `{none}` 时写入空字符串占位。

## 安全与数据目录

- 所有持久化数据（SQLite 索引 `mail_headers.db`、受控附件目录 `attachments/` 与 OAuth 令牌 `oauth_tokens.json`）均存储在 `data/plugin_data/astrbot_plugin_email/` 下。
- WebUI 邮件中心复用 AstrBot Dashboard 登录态，邮箱密码、授权码、代理密码与 OAuth 令牌绝不下发到浏览器。
- HTML 邮件先在服务端清除脚本、内嵌框架、表单与事件属性，再放进禁止脚本的沙箱 iframe 渲染；CSP 默认拦截全部远程资源（防止追踪像素），点击“显示图片”才加载远程图片，也可随时切回纯文本。
- 标为已读/未读只修改云端 `\Seen` 标记；“删除”是移到云端“已删除”文件夹（可恢复），“垃圾邮件”是移到“垃圾邮件”文件夹，两者都需要账户开启“允许 WebUI 整理邮件和文件夹”。

## 交流与反馈

使用问题、Bug 反馈和功能建议欢迎加群交流：

| 吟枢苑✨吟窝（插件反馈群） |
| :---: |
| 群号：1059351824 |
| <img src="https://raw.githubusercontent.com/yiyinfaith/astrbot_plugin_email/main/assets/qq-group-chat.jpg" alt="插件反馈群二维码" width="240" /> |

## 参考与许可

项目：[yiyinfaith/astrbot_plugin_email](https://github.com/yiyinfaith/astrbot_plugin_email)。本插件采用 [AGPL-3.0](LICENSE) 许可证发布，配置、视图与 API 依照 AstrBot v4.30+ 官方插件开发规范实现。

## 致谢

- 功能架构与核心协议实现参考并重构自 [Eco404/astrbot_plugin_email_assistant](https://github.com/Eco404/astrbot_plugin_email_assistant)（v3.0.0），完整第三方组件与许可说明见 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。
