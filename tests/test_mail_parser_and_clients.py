from __future__ import annotations

import hashlib
from email.message import EmailMessage
from pathlib import Path
from types import SimpleNamespace

import pytest
from astrbot_plugin_email.mail.imap_client import (
    decode_mailbox_name,
    encode_mailbox_name,
    parse_folder_list_item,
)
from astrbot_plugin_email.mail.parser import parse_mail, safe_attachment_filename
from astrbot_plugin_email.mail.smtp_client import build_draft_message


def test_parse_mail_html_and_attachments():
    msg = EmailMessage()
    msg["Subject"] = "项目进度更新"
    msg["From"] = "Alice <alice@example.com>"
    msg["Reply-To"] = "reply@example.com"
    msg["Date"] = "Mon, 07 Dec 2026 09:30:00 +0800"
    msg["Message-ID"] = "<msg-1@example.com>"
    msg.set_content("<p>第一行</p><script>alert(1)</script><p>第二行</p>", subtype="html")
    msg.add_attachment(b"hello", maintype="text", subtype="plain", filename="../evil.txt")

    parsed = parse_mail(msg.as_bytes(), uid=15)
    assert parsed.uid == 15
    assert parsed.subject == "项目进度更新"
    assert parsed.from_addr == "alice@example.com"
    assert parsed.reply_to == "reply@example.com"
    assert "第一行" in parsed.body and "第二行" in parsed.body
    assert "alert" not in parsed.body
    assert parsed.has_attachments is True
    assert safe_attachment_filename("../evil.txt") == "evil.txt"


def test_imap_modified_utf7_and_folder_list():
    for name in ("INBOX", "已发送", "工作/2026&归档", "Trash"):
        encoded = encode_mailbox_name(name)
        assert decode_mailbox_name(encoded) == name

    folder = parse_folder_list_item(b'(\\HasNoChildren \\Sent) "/" "&XfJT0ZAB-"')
    assert folder is not None
    assert folder.name == "已发送"
    assert folder.special_use == "sent"
    assert folder.selectable is True


def test_build_draft_message_with_attachment_integrity(tmp_path: Path):
    account = {
        "email": "me@example.com",
        "username": "me@example.com",
        "password": "app-password",
        "sender_name": "Agent 邮件中心",
    }
    file_path = tmp_path / "doc.txt"
    data = b"attachment-payload"
    file_path.write_bytes(data)
    att = SimpleNamespace(
        path=file_path,
        size_bytes=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
        content_type="text/plain",
        filename="report.txt",
    )

    msg = build_draft_message(
        account,
        ("to@example.com",),
        ("cc@example.com",),
        ("bcc@example.com",),
        "季度汇报",
        "正文内容",
        attachments=(att,),
    )
    assert msg["To"] == "to@example.com"
    assert msg["Cc"] == "cc@example.com"
    assert len(list(msg.iter_attachments())) == 1

    # 篡改文件后必须拒绝发送
    file_path.write_bytes(b"tampered-payload!!")
    with pytest.raises(ValueError, match="完整性|已改变"):
        build_draft_message(
            account, ("to@example.com",), (), (), "季度汇报", "正文内容", attachments=(att,)
        )
