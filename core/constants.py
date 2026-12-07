from __future__ import annotations

PLUGIN_NAME = "astrbot_plugin_email"
PLUGIN_DISPLAY_NAME = "Agent 邮件中心"
PLUGIN_VERSION = "1.0.0"
ASSET_VERSION = "1.0.0"

PAGE_API_PREFIX = f"/{PLUGIN_NAME}"
LOG_PREFIX = "[EmailCenter]"

EMAIL_TOOL_PROMPT_MARKER = "<!-- astrbot_plugin_email_tool_conversation_v1 -->"

EMAIL_READ_TOOL = "read_email"
EMAIL_SEND_TOOL = "send_email"

EMAIL_LLM_TOOL_NAMES = frozenset({EMAIL_READ_TOOL, EMAIL_SEND_TOOL})

# WebUI 云端校验默认冷却时间（分钟）
DEFAULT_VERIFICATION_COOLDOWN_MINUTES = 5
