from __future__ import annotations

import json
import re
from pathlib import Path

from astrbot_plugin_email.core.config import (
    CONFIG_SECTIONS,
    config_get,
    resolve_cache_retention_days,
)
from astrbot_plugin_email.core.constants import (
    ASSET_VERSION,
    PLUGIN_NAME,
    PLUGIN_VERSION,
)
from astrbot_plugin_email.core.prompts import REQUIRED_PROMPTS, load_prompts

ROOT = Path(__file__).resolve().parent.parent


def test_schema_sections_and_removed_groups():
    schema = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))

    # 已明确删除“邮件总结与翻译”和“邮件中心 WebUI”两个配置分组
    assert "mail_ai_settings" not in schema
    assert "webui_settings" not in schema

    # 所有配置项均与 CONFIG_SECTIONS 一致
    schema_nested_keys: dict[str, str] = {}
    for section_name, section in schema.items():
        if section.get("type") == "object":
            for key in section.get("items", {}):
                schema_nested_keys[key] = section_name
    assert schema_nested_keys == CONFIG_SECTIONS

    # 敏感密码字段必须启用 secret: true
    account_items = schema["mail_accounts"]["templates"]["email_account"]["items"]
    for secret_key in ("password", "smtp_password", "proxy_password"):
        assert account_items[secret_key].get("secret") is True

    # storage_settings 精简为 5 个核心项，底层调度参数内置不暴露
    storage_items = schema["storage_settings"]["items"]
    assert set(storage_items.keys()) == {
        "local_index_enabled",
        "local_index_all_folders",
        "body_cache_mode",
        "cache_retention_days",
        "attachment_cache_max_total_mb",
    }
    # 统一缓存保留天数优先读新键，并平滑回退旧键
    assert resolve_cache_retention_days(
        {"storage_settings": {"cache_retention_days": 45, "body_cache_retention_days": 90}},
        legacy_key="body_cache_retention_days",
    ) == 45
    assert resolve_cache_retention_days(
        {"storage_settings": {"attachment_retention_days": 30}},
        legacy_key="attachment_retention_days",
    ) == 30
    assert config_get({"storage_settings": {"local_index_sync_batch_size": 120}}, "local_index_sync_batch_size", 100) == 120


def test_schema_exposes_builtin_placeholder_and_narration_prompt():
    schema = json.loads((ROOT / "_conf_schema.json").read_text(encoding="utf-8"))
    prompts = load_prompts()
    notif = schema["notification_settings"]["items"]

    assert notif["official_history_placeholder"]["default"] == prompts["history_placeholder"]
    assert notif["narration_prompt"]["default"] == prompts["default_narration"]
    assert notif["official_history_placeholder"]["default"].strip()
    assert notif["narration_prompt"]["default"].strip()

    # 提示词中不再包含总结与翻译相关键
    for removed in ("tool_process_message_description", "mail_content_system", "mail_summary", "mail_translate"):
        assert removed not in prompts
        assert removed not in REQUIRED_PROMPTS


def test_metadata_and_i18n_v430_spec():
    metadata_text = (ROOT / "metadata.yaml").read_text(encoding="utf-8")
    assert f"name: {PLUGIN_NAME}" in metadata_text
    assert "display_name: Agent 邮件中心" in metadata_text
    assert f"version: v{PLUGIN_VERSION}" in metadata_text
    assert "author: 一吟Faith" in metadata_text
    assert 'astrbot_version: ">=4.30.0,<5"' in metadata_text
    assert "views:" in metadata_text
    assert "target: plugin_page" in metadata_text

    # 确认没有使用已废弃的 @register 或 text_chat，且不使用 command_group 与 tool_ 前缀
    main_text = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "@register" not in main_text
    assert "command_group" not in main_text
    assert "def tool_" not in main_text
    for cmd in ('@filter.command("邮箱帮助")', '@filter.command("邮箱列表")', '@filter.command("查看邮箱")', '@filter.command("查看邮件")'):
        assert cmd in main_text
    notif_text = (ROOT / "services" / "notification_service.py").read_text(encoding="utf-8")
    assert "text_chat" not in notif_text
    assert "llm_generate" in notif_text

    for locale in ("zh-CN", "en-US"):
        i18n = json.loads((ROOT / ".astrbot-plugin" / "i18n" / f"{locale}.json").read_text(encoding="utf-8"))
        assert "views" in i18n
        assert "pages" not in i18n
        assert i18n["views"]["mailbox"]["title"].strip()


def test_webui_assets_versioning_bindings_and_cleanliness():
    view_dir = ROOT / "views" / "mailbox"
    assert (view_dir / "index.html").is_file()
    assert not (ROOT / "pages").exists()

    html = (view_dir / "index.html").read_text(encoding="utf-8")
    app_js = (view_dir / "app.js").read_text(encoding="utf-8")
    css = (view_dir / "style.css").read_text(encoding="utf-8")

    # 静态资源缓存键同步 ASSET_VERSION
    assert f"./style.css?v={ASSET_VERSION}" in html
    assert f"./app.js?v={ASSET_VERSION}" in html
    assert f"./custom-select.js?v={ASSET_VERSION}" in app_js

    # 与作者其他插件面板（AIGen 管理中心等）一致的配色与圆角令牌
    assert "#f5f7fa" in css
    assert "#1a1a1a" in css
    assert "#3c96ca" in css
    assert "--radius: 8px" in css
    assert 'html[data-theme="dark"]' in css

    # 确认没有总结与翻译残留，也没有冗余第三方前端脚本
    for forbidden in ("markdown-it", "dompurify", "summarize", "translate", "总结邮件", "翻译邮件", "processing-modal"):
        assert forbidden not in html
        assert forbidden not in app_js

    # 静态对比：app.js 中引用的所有固定 DOM ID 都在 index.html 中存在（排除动态创建的 #detail-verification）
    html_ids = set(re.findall(r'\bid="([^"]+)"', html))
    js_ids = set(re.findall(r'\$\("#([^"]+)"\)', app_js))
    dynamic_ids = {"detail-verification"}
    missing_ids = (js_ids - dynamic_ids) - html_ids
    assert not missing_ids, f"app.js 引用了不存在的 DOM ID: {missing_ids}"
