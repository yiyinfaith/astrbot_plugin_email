# Agent 邮件中心 (`astrbot_plugin_email`)

<p align="center"><img src="https://raw.githubusercontent.com/yiyinfaith/astrbot_plugin_email/main/logo.png" alt="Agent Mail Center Logo" width="160" height="160" /></p>

面向 **AstrBot v4.30+** 的个人多邮箱工作台：**Agent（LLM 工具）能安全检索、阅读、下载附件并经二次确认后起草发信，人也能在插件 WebUI 邮件中心直接收发邮件、回复/转发、管理附件与多邮箱文件夹**。

## 核心能力

- **多邮箱 IMAP / SMTP 工作台**：支持 SSL / STARTTLS、按账户独立开关收信/查询/发送/整理权限，以及账户级 HTTP CONNECT / SOCKS4 / SOCKS5 代理。
- **本地 SQLite 索引与缓存**：自动渐进同步邮件头与历史回填、跨文件夹按需缓存正文与受控附件（独立容量配额与保留天数）、云端删除/移动核对。
- **新邮件自动监控与通知**：支持三种模式——`title` 仅发标题、`llm` 结合当前会话人格调用 `llm_generate` 转述（可选写入官方对话历史）、`cron` 创建一次性官方主动 Agent 任务转述。
- **Agent 安全写信工作流**：私聊内支持读取邮件、列/下附件、引用聊天文件或图片起草新邮件/线程回复；创建草稿后必须由用户在下一条真实私聊消息中输入一次性确认码才会发送。
- **AstrBot 风格 WebUI 邮件中心**：独立插件页面（`插件 → Agent 邮件中心 → 邮件中心`），支持桌面双栏与手机端适配、亮/暗主题同步、写新邮件/回复/转发、附件拖拽上传与下载、文件夹整理、Agent 草稿审核以及一键测试 IMAP/SMTP 连通性。

## 快速开始

1. 安装插件（要求 AstrBot `>=4.30.0,<5`），进入 **AstrBot WebUI → 插件 → Agent 邮件中心 → 配置**。
2. 在 **邮箱账户 (`mail_accounts`)** 中新增一个或多个账户，填写：
   - `account_id`：稳定且唯一的英文标识（如 `personal_mail`）；
   - `owner_user_id`：绑定的私聊用户 ID（OneBot 填 QQ 号，误粘贴完整私聊 UMO 时自动提取）；
   - `target_platform`：目标消息平台名或实例 ID（如 `aiocqhttp`、`telegram`、`discord`、`lark`）；
   - `email`、`username`、`password`（请使用邮箱服务商签发的**应用密码或授权码**，不要填网页登录密码）；
   - IMAP / SMTP 主机、端口与安全模式。
3. 保存配置后，在私聊发送 `/email test` 或打开 **插件 → Agent 邮件中心 → 邮件中心 → 账户概览** 点击 **测试连接** 验证登录。

### 常见邮箱服务器参考

| 服务商 | IMAP (SSL) | SMTP (SSL) | SMTP (STARTTLS) |
| --- | --- | --- | --- |
| QQ 邮箱 | `imap.qq.com:993` | `smtp.qq.com:465` | `smtp.qq.com:587` |
| Gmail | `imap.gmail.com:993` | `smtp.gmail.com:465` | `smtp.gmail.com:587` |
| Outlook / Microsoft 365 | `outlook.office365.com:993` | — | `smtp.office365.com:587` |

> 当前版本支持用户名 + 应用密码/授权码认证，不支持 OAuth2。账户级代理填写 `proxy_host` 时只填主机名或 IP（如 `127.0.0.1`），不要带 `http://` 或 `socks5://` 前缀。

## 私聊命令

所有命令均限私聊执行，支持 `/email` 与 `/邮箱` 前缀及中文子命令别名：

| 命令 | 说明 |
| --- | --- |
| `/email help`（`/邮箱 帮助`） | 查看命令帮助 |
| `/email status [账户]`（`/邮箱 状态`） | 查看邮箱状态、索引进度与正文缓存 |
| `/email test [账户]`（`/邮箱 测试`） | 测试 IMAP 与 SMTP 登录（仅执行 NOOP，不发测试信） |
| `/email check [账户]`（`/邮箱 检查`） | 立即检查新邮件并推送通知（首次自动建立 UID 基线） |
| `/email sync [账户]`（`/邮箱 同步`） | 立即同步本地索引并核对云端删除状态 |
| `/email list <账户> [YYYY-MM-DD]`（`/邮箱 列表`） | 列出指定日期以来的邮件（默认近 7 天） |
| `/email show <账户> <UID>`（`/邮箱 详情`） | 查看指定 UID 邮件正文详情 |
| `/email send <账户> <收件人> <主题>\|<正文>`（`/邮箱 发送`） | 发送纯文本邮件（主题与正文用半角 `\|` 分隔） |
| `/email reply <账户> <UID> <正文>`（`/邮箱 回复`） | 保留线程头（`In-Reply-To` / `References`）回复邮件 |

示例：

```text
/email list personal_mail 2026-07-01
/email show personal_mail 1288
/email send personal_mail recipient@example.com 会议确认|明天上午十点准时开始。
/email reply personal_mail 1288 收到，已同步安排。
```

## Agent 函数工具

插件在真实用户私聊中按权限动态注入所需工具（非私聊或定时任务等合成事件自动移除）：

| 工具名 | 说明 |
| --- | --- |
| `email_list_accounts` | 列出当前用户可用的邮箱账户 |
| `email_query_mailbox` | 按 `operation` 执行 `list`、`latest`、`read`、`attachments`、`download_attachment` |
| `email_create_draft` | 创建新邮件草稿（需开启 `llm_mail_write_enabled`） |
| `email_create_reply_draft` | 为指定 UID 创建带线程头的回复草稿（默认不复制原邮件附件） |
| `email_confirm_send` | 验证下一条用户真实私聊消息中的 `确认发送 <确认码>` 后原子发送 |
| `email_cancel_draft` | 取消当前用户未发送的 Agent 草稿 |

**安全草稿规则**：Agent 调用写信工具只会写入本地 `pending_review` 草稿，返回收件人、主题、正文、附件明细及一次性确认指令（如 `确认发送 ABCD-2345`）。用户须在**下一条独立私聊消息**原样发送确认指令，或在 WebUI 邮件中心人工审核通过后才能发送；编辑草稿会使旧确认码立即失效。

## 通知与转述配置说明

在 **新邮件通知与转述 (`notification_settings`)** 中：

- **通知模式 (`notification_mode`)**：
  - `title`：不调用 LLM，仅发送新邮件标题与 UID；
  - `llm`：加载当前会话生效人格，通过 AstrBot `llm_generate` 生成简短转述；
  - `cron`：调用 AstrBot 官方定时任务安排一次性主动 Agent 任务进行转述。
- **官方历史用户占位内容 (`official_history_placeholder`)** 与 **邮件转述提示词 (`narration_prompt`)**：均已将内置默认文本直接展示在配置表单中，可直接修改；留空时会自动回退到内置默认文本；`official_history_placeholder` 仅填写 `{none}` 时写入空字符串占位。

## 安全与数据目录

- 所有持久化数据（SQLite 索引 `mail_headers.db` 与受控附件目录 `attachments/`）均存储在 `data/plugin_data/astrbot_plugin_email/` 下。
- WebUI 邮件中心复用 AstrBot Dashboard 登录态，邮箱密码、授权码与代理密码绝不下发到浏览器；正文仅按纯文本安全渲染，不执行邮件 HTML 或脚本。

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
