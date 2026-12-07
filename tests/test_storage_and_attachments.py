from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import pytest
from astrbot_plugin_email.mail.parser import ParsedMail
from astrbot_plugin_email.services.draft_service import (
    confirmation_code_from_user_message,
    confirmation_present_in_user_message,
    confirmation_token_hash,
)
from astrbot_plugin_email.storage.attachment_store import (
    AttachmentQuotaError,
    AttachmentStore,
)
from astrbot_plugin_email.storage.db_version import DatabaseVersionError
from astrbot_plugin_email.storage.index_store import MailHeaderIndex


def _sample_mail(uid: int, subject: str = "测试", message_id: str = "") -> ParsedMail:
    return ParsedMail(
        uid=uid,
        subject=subject,
        from_name="Sender",
        from_addr="sender@example.com",
        reply_to="sender@example.com",
        date="2026-12-07 10:00:00",
        timestamp=1796608800.0 + uid,
        body=f"正文 {uid}",
        has_attachments=False,
        message_id=message_id or f"<m-{uid}@example.com>",
        references="",
    )


def test_index_sync_pagination_and_no_ai_cache_table(tmp_path: Path):
    index = MailHeaderIndex(tmp_path / "mail_headers.db")
    index.initialize()

    with sqlite3.connect(index.path) as conn:
        tables = {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
    assert "mail_ai_cache" not in tables
    assert "mail_headers" in tables
    assert "mail_drafts" in tables
    assert "mail_attachments" in tables

    mails = [_sample_mail(i, f"通知 {i}") for i in range(1, 6)]
    index.apply_sync("acc1", "INBOX", 100, 5, mails)
    page1, has_more = index.list_headers_page("acc1", "INBOX", limit=3)
    assert [m.uid for m in page1] == [5, 4, 3]
    assert has_more is True

    page2, has_more2 = index.list_headers_page(
        "acc1", "INBOX", limit=3, before_date_ts=page1[-1].date_ts, before_uid=page1[-1].uid
    )
    assert [m.uid for m in page2] == [2, 1]
    assert has_more2 is False

    # 缓存正文并在不同文件夹间按 message_key 复用
    index.cache_body("acc1", "INBOX", 100, 5, "完整正文内容", 1024 * 1024)
    index.apply_sync("acc1", "Archive", 200, 1, [_sample_mail(1, "通知 5", message_id="<m-5@example.com>")])
    cached = index.get_cached_body("acc1", "Archive", 200, 1)
    assert cached is not None and cached.body_text == "完整正文内容"


def test_unversioned_database_is_rejected(tmp_path: Path):
    db = tmp_path / "legacy.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE legacy_only (id INTEGER PRIMARY KEY)")
    index = MailHeaderIndex(db)
    with pytest.raises(DatabaseVersionError):
        index.initialize()


def test_draft_confirmation_and_attachment_protection(tmp_path: Path):
    index = MailHeaderIndex(tmp_path / "mail_headers.db")
    index.initialize()
    store = AttachmentStore(index, max_total_bytes=120, retention_days=90)

    src = tmp_path / "a.bin"
    src.write_bytes(b"a" * 80)
    att1 = store.import_file("acc1", src, filename="a.bin")

    draft = index.create_draft(
        "acc1",
        to_addrs=("to@example.com",),
        subject="主题",
        body_text="内容",
        source="bot",
        owner_umo="aiocqhttp:FriendMessage:1001",
        owner_sender_id="1001",
        status="pending_review",
        attachment_ids=(att1.attachment_id,),
    )

    # 被未完成草稿引用的附件受保护，空间不足时新文件必须被拒绝
    src2 = tmp_path / "b.bin"
    src2.write_bytes(b"b" * 80)
    with pytest.raises(AttachmentQuotaError):
        store.import_file("acc1", src2, filename="b.bin")

    # 一次性确认码校验
    code = "ABCD-2345"
    assert confirmation_code_from_user_message("确认发送 abcd-2345") == code
    assert confirmation_present_in_user_message("确认发送 ABCD-2345", code) is True
    assert confirmation_present_in_user_message("帮我确认发送 ABCD-2345", code) is False

    index.create_draft_confirmation(
        draft.draft_id,
        draft.revision,
        confirmation_token_hash(code),
        "aiocqhttp:FriendMessage:1001",
        "1001",
        time.time() + 300,
    )
    claimed = index.claim_confirmed_draft_send(
        draft.draft_id,
        confirmation_token_hash(code),
        "aiocqhttp:FriendMessage:1001",
        "1001",
    )
    assert claimed.status == "sending"
    finished = index.finish_draft_send(claimed.draft_id, claimed.revision, success=True)
    assert finished.status == "sent"

    # 草稿已发送后，旧附件可回收，新附件即可顺利写入
    att2 = store.import_file("acc1", src2, filename="b.bin")
    assert att2.size_bytes == 80
