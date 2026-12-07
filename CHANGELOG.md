# 更新日志 (Changelog)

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
