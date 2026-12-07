# 更新日志 (Changelog)

## v1.0.2 (2026-12-07)

- 邮件中心改回左侧导航：品牌与「收件箱 / 写信与草稿 / 账户概览」放在左栏，选中项主色浅底；页面标题、账户切换、同步与写信按钮移到主区顶部。手机上左栏变为顶部横向导航。
- 收紧三栏最小宽度，嵌在 AstrBot 面板里的常见宽度下仍保持文件夹、列表、正文三栏。
- 重新绘制插件 logo（信封 + 纸飞机）。

## v1.0.1 (2026-12-07)

### 问题修复
- **IMAP 可写会话不再发送 `CLOSE`**：移动/复制/建文件夹等可写操作结束时改用 `UNSELECT`（服务器不支持时直接登出），避免 `CLOSE` 隐式清除其他客户端标记为删除的邮件。
- **IMAP 登录或选择文件夹失败时释放连接**：建立连接后的任一步骤出错都会关闭套接字，不再泄漏连接。
- **不存在的 UID 统一报「邮件不存在」**：读取结构时找不到邮件不再抛出难以理解的解析错误。
- **邮件列表的附件标记生效**：同步邮件头时批量读取 `BODYSTRUCTURE`，列表中的「📎 附件」标记与 Agent 检索结果现在能正确反映邮件是否含附件。
- **发出的邮件带 `Date` 与 `Message-ID` 头**：避免部分收件服务器判为可疑邮件或无法串联回复。
- **SMTP STARTTLS 握手失败时关闭连接**。
- **定时转述不再强制使用 Asia/Shanghai 时区**：跟随计划时间自身的时区，未知时交由 AstrBot 默认处理。
- **上传 0 字节附件不再误清附件缓存**；正文截断提示改为按实际长度判断。
- 插件帮助文本中的指令名与实际指令「邮箱帮助」保持一致。

### WebUI 与外观
- 邮件中心改用与 AIGen 管理中心等插件一致的面板风格：页头品牌区、状态指标卡、下划线标签页、白底描边卡片、主色浅底选中态，亮/暗色跟随 AstrBot。
- 原左侧导航栏改为页头账户下拉菜单（查询已关闭的账户显示为不可选），附件缓存与索引状态改为三张指标卡；文件夹面板在窄屏下收成一行，刷新、新建按钮保持可用。
- 新增邮件列表计数行；按钮、徽章、弹窗与自绘下拉菜单统一为 8px 圆角风格。
- 重新绘制插件 logo。

## v1.0.0 (2026-12-07)

基于 [Eco404/astrbot_plugin_email_assistant](https://github.com/Eco404/astrbot_plugin_email_assistant) (v3.0.0) 的功能底座，全面面向 **AstrBot v4.30+** 重构为 `astrbot_plugin_email`（Agent 邮件中心）：

### 规范升级与架构重构
- **全面适配 AstrBot v4.30+**：
  - 移除已废弃的 `@register` 装饰器，由 `metadata.yaml` 统一声明元数据，并声明 `astrbot_version: ">=4.30.0,<5"` 与 `category: productivity`。
  - 新邮件人格转述升级为 `context.llm_generate(...)` 与 `context.get_current_chat_provider_id(...)`，移除旧版直接 `provider.text_chat(...)` 调用。
  - 修复 AstrBot v4.30 下 `PersonaManager.resolve_selected_persona` 新签名（2 参数 / 3 元组返回）与 `SendMessageToUserTool` 新模块路径兼容问题。
  - 官方对话历史归档优先使用 `context.conversations` 与 `UserMessageSegment` / `AssistantMessageSegment` / `TextPart`。
  - 数据存储统一使用 `astrbot.api.util.get_astrbot_plugin_data_path()` 落盘至 `data/plugin_data/astrbot_plugin_email/`。
  - 独立页面由旧版 `pages/mailbox/` 迁移至规范的 `views/mailbox/`，`metadata.yaml` 使用 `views:` 声明（`target: plugin_page`），`.astrbot-plugin/i18n/` 迁移至 `views` 键，前端桥接升级为 `window.AstrBotPluginView` 并为静态资源添加版本缓存键 `?v=1.0.0`。
- **模块化代码拆分**：将原先超大单文件拆分为 `core/`、`mail/`、`storage/`、`services/`、`handlers/` 与精简 `main.py` 装配入口，并修复 `/邮箱 发送` 与 `/邮箱 回复` 中文别名的参数解析问题。

### 功能精简与体验增强
- **移除「邮件总结与翻译」功能与「邮件中心 WebUI」配置组**：清理总结/翻译相关配置、数据库表、LLM 工具、后端路由、提示词与前端冗余依赖（不再内置 `markdown-it` 与 `DOMPurify`），保留完整 WebUI 邮件中心。
- **内置默认文案可见化**：将「官方历史用户占位内容」与「邮件转述提示词」的内置默认文本直接写入 `_conf_schema.json` 的 `default`，方便用户在配置页直观查看和微调。
- **强化人机双用 WebUI 邮件中心**：
  - 按 AstrBot v4.30 面板风格重构视觉（亮 `#f2f2f7` / 暗 `#1a1a1a`、主色 `#3c96ca`、统一圆角体系、左栏导航、自绘下拉菜单与底部 snackbar）。
  - 新增「写新邮件」快捷入口、邮件「转发」与「原邮件附件一键转存到草稿」、草稿区拖拽上传附件、草稿状态筛选与待审核角标，以及「账户概览」页一键测试 IMAP/SMTP 连通性。
  - 区分手动草稿（支持直接校验并确认发送）与 Agent 草稿（保持严格的先人工审核通过再确认发送流程）。
