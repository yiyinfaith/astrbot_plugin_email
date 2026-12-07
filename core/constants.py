from __future__ import annotations

PLUGIN_NAME = "astrbot_plugin_email"
PLUGIN_DISPLAY_NAME = "Agent 邮件中心"
PLUGIN_VERSION = "1.0.0"
ASSET_VERSION = "1.0.0"

PAGE_API_PREFIX = f"/{PLUGIN_NAME}"
LOG_PREFIX = "[EmailCenter]"

EMAIL_TOOL_PROMPT_MARKER = "<!-- astrbot_plugin_email_tool_conversation_v1 -->"

EMAIL_ACCOUNT_TOOL = "email_list_accounts"
EMAIL_QUERY_TOOL = "email_query_mailbox"
EMAIL_CREATE_DRAFT_TOOL = "email_create_draft"
EMAIL_REPLY_TOOL = "email_create_reply_draft"
EMAIL_CONFIRM_SEND_TOOL = "email_confirm_send"
EMAIL_CANCEL_DRAFT_TOOL = "email_cancel_draft"

EMAIL_QUERY_TOOL_NAMES = frozenset({EMAIL_QUERY_TOOL})
EMAIL_SEND_TOOL_NAMES = frozenset(
    {
        EMAIL_CREATE_DRAFT_TOOL,
        EMAIL_REPLY_TOOL,
        EMAIL_CONFIRM_SEND_TOOL,
        EMAIL_CANCEL_DRAFT_TOOL,
    }
)
EMAIL_LLM_TOOL_NAMES = frozenset({EMAIL_ACCOUNT_TOOL}) | EMAIL_QUERY_TOOL_NAMES | EMAIL_SEND_TOOL_NAMES

# WebUI 云端校验默认冷却时间（分钟）
DEFAULT_VERIFICATION_COOLDOWN_MINUTES = 5
