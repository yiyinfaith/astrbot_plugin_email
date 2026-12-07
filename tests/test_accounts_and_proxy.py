from __future__ import annotations

import pytest
from astrbot_plugin_email.core.accounts import (
    account_owner_user_id,
    account_target_platform,
    extract_command_args,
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


def test_extract_chinese_command_args():
    assert extract_command_args("/查看邮箱 工作箱 2026-12-01", "查看邮箱") == [
        "工作箱",
        "2026-12-01",
    ]
    assert extract_command_args("查看邮件 1288", "查看邮件") == ["1288"]
    assert extract_command_args("/查看邮件 工作箱 1288", "查看邮件") == ["工作箱", "1288"]
    assert extract_command_args("邮箱列表", "邮箱列表") == []


def test_visible_and_resolve_accounts():
    cfg = {
        "mail_accounts": [
            {
                "account_id": "work",
                "name": "工作箱",
                "email": "work@example.com",
                "owner_user_id": "1001",
                "enabled": True,
            },
            {
                "account_id": "life",
                "name": "生活箱",
                "email": "life@example.com",
                "owner_user_id": "1002",
                "enabled": True,
            },
            {
                "account_id": "off",
                "name": "停用箱",
                "email": "off@example.com",
                "owner_user_id": "1001",
                "enabled": False,
            },
        ],
        "general_settings": {"admin_uids": ["9999"]},
    }
    assert [a["account_id"] for a in visible_accounts(cfg, sender_id="1001")] == ["work"]
    assert [a["account_id"] for a in visible_accounts(cfg, sender_id="9999")] == ["work", "life"]

    acc, err = resolve_account(visible_accounts(cfg, sender_id="1001"), "")
    assert err == "" and acc["account_id"] == "work"

    # 支持按邮箱地址匹配
    acc_by_email, err_email = resolve_account(
        visible_accounts(cfg, sender_id="9999"), "LIFE@example.com"
    )
    assert err_email == "" and acc_by_email["account_id"] == "life"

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
