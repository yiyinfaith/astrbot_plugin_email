from __future__ import annotations

import pytest
from astrbot_plugin_email.core.accounts import (
    account_owner_user_id,
    account_target_platform,
    command_payload,
    parse_reply_payload,
    parse_send_payload,
    resolve_account,
    visible_accounts,
)
from astrbot_plugin_email.core.proxy import proxy_config_from_account


def test_private_umo_extraction_and_platform_fallback():
    acc = {"owner_user_id": "tg_bot:FriendMessage:987654", "target_platform": ""}
    assert account_owner_user_id(acc) == "987654"
    assert account_target_platform(acc) == "tg_bot"

    acc2 = {"owner_user_id": "123456", "target_platform": "aiocqhttp"}
    assert account_owner_user_id(acc2) == "123456"
    assert account_target_platform(acc2) == "aiocqhttp"


def test_command_payload_supports_chinese_aliases():
    en_payload = command_payload("/email send mail_1 user@example.com 主题|正文内容", ("send", "发送"))
    assert parse_send_payload(en_payload) == ("mail_1", "user@example.com", "主题", "正文内容")

    zh_payload = command_payload("/邮箱 发送 mail_1 user@example.com 测试主题|你好世界", ("send", "发送"))
    assert parse_send_payload(zh_payload) == ("mail_1", "user@example.com", "测试主题", "你好世界")

    zh_reply = command_payload("/邮箱 回复 mail_1 42 已收到，谢谢", ("reply", "回复"))
    assert parse_reply_payload(zh_reply) == ("mail_1", 42, "已收到，谢谢")


def test_visible_and_resolve_accounts():
    cfg = {
        "mail_accounts": [
            {"account_id": "work", "name": "工作箱", "owner_user_id": "1001", "enabled": True},
            {"account_id": "life", "name": "生活箱", "owner_user_id": "1002", "enabled": True},
            {"account_id": "off", "name": "停用箱", "owner_user_id": "1001", "enabled": False},
        ],
        "general_settings": {"admin_uids": ["9999"]},
    }
    assert [a["account_id"] for a in visible_accounts(cfg, sender_id="1001")] == ["work"]
    assert [a["account_id"] for a in visible_accounts(cfg, sender_id="9999")] == ["work", "life"]

    acc, err = resolve_account(visible_accounts(cfg, sender_id="1001"), "")
    assert err == "" and acc["account_id"] == "work"

    acc, err = resolve_account(visible_accounts(cfg, sender_id="9999"), "")
    assert acc is None and "请指定" in err


def test_proxy_validation():
    none_proxy = proxy_config_from_account({"proxy_type": "none"})
    assert not none_proxy.enabled

    socks_proxy = proxy_config_from_account(
        {"proxy_type": "socks5", "proxy_host": "127.0.0.1", "proxy_port": 1080}
    )
    assert socks_proxy.enabled and socks_proxy.host == "127.0.0.1"

    with pytest.raises(ValueError, match="不要包含"):
        proxy_config_from_account(
            {"proxy_type": "http", "proxy_host": "http://127.0.0.1", "proxy_port": 7890}
        )
