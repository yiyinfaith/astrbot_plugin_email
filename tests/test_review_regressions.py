"""代码审查中发现的缺陷的回归测试。"""

from __future__ import annotations

import asyncio
import imaplib
from pathlib import Path
from types import SimpleNamespace

import pytest
from astrbot_plugin_email.mail import imap_client
from astrbot_plugin_email.mail.imap_client import (
    ImapMailbox,
    MailNotFoundError,
    sync_headers,
    transfer_message,
)
from astrbot_plugin_email.mail.smtp_client import build_draft_message
from astrbot_plugin_email.services.notification_service import (
    MailNotificationService,
)
from astrbot_plugin_email.storage.attachment_store import AttachmentStore
from astrbot_plugin_email.storage.index_store import MailHeaderIndex

ACCOUNT = {
    "account_id": "acc1",
    "email": "me@example.com",
    "username": "me@example.com",
    "password": "secret",
    "imap_host": "imap.example.com",
    "imap_port": 993,
    "imap_security": "ssl",
}

HEADER_BYTES = (
    b"Subject: hello\r\nFrom: A <a@example.com>\r\n"
    b"Date: Mon, 07 Dec 2026 10:00:00 +0800\r\nMessage-ID: <m-{uid}@x>\r\n\r\n"
)
PLAIN_STRUCTURE = b'("text" "plain" ("charset" "utf-8") NIL NIL "7bit" 5 1 NIL NIL NIL)'


class FakeImap:
    """模拟 imaplib 连接，按 UID 返回 BODYSTRUCTURE 和邮件头。"""

    instances: list["FakeImap"] = []
    capabilities_value: tuple[str, ...] = ("IMAP4REV1", "MOVE", "UNSELECT")
    login_error: Exception | None = None
    structures: dict[int, bytes] = {}

    def __init__(self, *args, **kwargs) -> None:
        self.calls: list[tuple] = []
        self.state = "AUTH"
        self.capabilities = self.capabilities_value
        self.untagged = {"UIDVALIDITY": [b"7"], "UIDNEXT": [b"10"]}
        FakeImap.instances.append(self)

    def login(self, user, password):
        self.calls.append(("login",))
        if FakeImap.login_error is not None:
            raise FakeImap.login_error
        return "OK", [b"ok"]

    def _simple_command(self, *args):
        return "OK", [b""]

    def select(self, mailbox, readonly=False):
        self.calls.append(("select", readonly))
        self.state = "SELECTED"
        return "OK", [b"3"]

    def response(self, name):
        return name, self.untagged.pop(name, [None])

    def uid(self, command, *args):
        command = command.upper()
        self.calls.append(("uid", command, *args))
        if command == "SEARCH":
            return "OK", [b" ".join(str(uid).encode() for uid in sorted(self.structures))]
        if command == "FETCH":
            uid_set, query = args
            data: list = []
            for uid in [int(item) for item in uid_set.split(",")]:
                if uid not in self.structures:
                    continue
                if "BODYSTRUCTURE" in query:
                    structure = self.structures[uid]
                    if b"{" in structure:
                        head, rest = structure.split(b"\r\n", 1)
                        literal, tail = rest[:8], rest[8:]
                        data.append((f"{uid} (UID {uid} BODYSTRUCTURE ".encode() + head, literal))
                        data.append(tail + b")")
                    else:
                        data.append(f"{uid} (UID {uid} BODYSTRUCTURE ".encode() + structure + b")")
                else:
                    head = HEADER_BYTES.replace(b"{uid}", str(uid).encode())
                    data.append((f"{uid} (UID {uid} BODY[HEADER] {{{len(head)}}}".encode(), head))
                    data.append(b")")
            return "OK", data or [None]
        return "OK", [b""]

    def close(self):
        self.calls.append(("close",))
        self.state = "AUTH"
        return "OK", [b""]

    def unselect(self):
        self.calls.append(("unselect",))
        self.state = "AUTH"
        return "OK", [b""]

    def logout(self):
        self.calls.append(("logout",))
        return "BYE", [b""]

    def shutdown(self):
        self.calls.append(("shutdown",))

    def noop(self):
        return "OK", [b""]


@pytest.fixture
def fake_imap(monkeypatch):
    FakeImap.instances = []
    FakeImap.login_error = None
    FakeImap.capabilities_value = ("IMAP4REV1", "MOVE", "UNSELECT")
    FakeImap.structures = {3: PLAIN_STRUCTURE}
    monkeypatch.setattr(imap_client.imaplib, "IMAP4_SSL", FakeImap)
    return FakeImap


def test_writable_mailbox_never_sends_close(fake_imap):
    """可写模式下 CLOSE 会清除其他客户端标记删除的邮件，必须改用 UNSELECT。"""
    transfer_message(ACCOUNT, "INBOX", "Archive", 3, 7, move=True)
    calls = [call[0] for call in fake_imap.instances[-1].calls]
    assert "close" not in calls
    assert "unselect" in calls
    assert calls[-1] == "logout"


def test_writable_mailbox_without_unselect_just_logs_out(fake_imap):
    fake_imap.capabilities_value = ("IMAP4REV1", "MOVE")
    transfer_message(ACCOUNT, "INBOX", "Archive", 3, 7, move=False)
    calls = [call[0] for call in fake_imap.instances[-1].calls]
    assert "close" not in calls and "unselect" not in calls
    assert calls[-1] == "logout"


def test_readonly_mailbox_still_closes(fake_imap):
    with ImapMailbox(ACCOUNT, 5):
        pass
    calls = [call[0] for call in fake_imap.instances[-1].calls]
    assert calls[-2:] == ["close", "logout"]


def test_failed_login_releases_connection(fake_imap):
    fake_imap.login_error = imaplib.IMAP4.error("bad password")
    with pytest.raises(imaplib.IMAP4.error):
        with ImapMailbox(ACCOUNT, 5):
            pass
    assert ("shutdown",) in fake_imap.instances[-1].calls


def test_missing_uid_is_reported_as_not_found(fake_imap):
    with ImapMailbox(ACCOUNT, 5) as mailbox:
        with pytest.raises(MailNotFoundError):
            mailbox.fetch_structure(99)
        with pytest.raises(MailNotFoundError):
            mailbox.fetch_uid(99)


def test_header_sync_marks_attachments(fake_imap):
    filename_literal = b'"a.pdf"'.ljust(8)
    fake_imap.structures = {
        3: PLAIN_STRUCTURE,
        4: (
            b'(("text" "plain" ("charset" "utf-8") NIL NIL "7bit" 5 1 NIL NIL NIL)'
            b'("application" "pdf" ("name" {8}\r\n' + filename_literal + b') NIL NIL "base64" 100 NIL '
            b'("attachment" ("filename" "a.pdf")) NIL) "mixed")'
        ),
    }
    result = sync_headers(ACCOUNT, None, 0, imap_client.datetime(2026, 1, 1))
    flags = {mail.uid: mail.has_attachments for mail in result.headers}
    assert flags == {3: False, 4: True}


def test_sent_mail_has_date_and_message_id():
    message = build_draft_message(
        ACCOUNT, ["to@example.com"], [], [], "主题", "正文"
    )
    assert message["Date"]
    assert message["Message-ID"].endswith("@example.com>")


def test_zero_byte_upload_does_not_evict_cache(tmp_path: Path):
    index = MailHeaderIndex(tmp_path / "mail_headers.db")
    index.initialize()
    store = AttachmentStore(index, max_total_bytes=1024, retention_days=30)
    source = tmp_path / "keep.bin"
    source.write_bytes(b"x" * 400)
    kept = store.import_file("acc1", source, filename="keep.bin")

    def write_empty(path: Path, _max_bytes: int) -> None:
        path.write_bytes(b"")

    store.receive_file("acc1", write_empty, filename="empty.txt", expected_size=0)
    assert store.get(kept.attachment_id, "acc1").size_bytes == 400


def test_cron_narration_does_not_force_shanghai_timezone():
    captured = {}

    class CronManager:
        async def add_active_job(self, **kwargs):
            captured.update(kwargs)

    plugin = SimpleNamespace(
        config={},
        context=SimpleNamespace(cron_manager=CronManager()),
        _log_mail_operation=lambda *args, **kwargs: None,
    )
    service = MailNotificationService(plugin)
    mail = SimpleNamespace(uid=5)
    asyncio.run(
        service.schedule_narration(
            {"account_id": "acc1", "owner_user_id": "1"}, mail, "aiocqhttp:FriendMessage:1", "p"
        )
    )
    assert captured["timezone"] != "Asia/Shanghai"
    assert captured["run_at"].tzinfo is not None
