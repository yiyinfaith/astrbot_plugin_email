"""v1.1.0 新功能：IDLE、已读状态、HTML 正文、正文搜索、缓存格式版本、合并通知、OAuth2。"""

from __future__ import annotations

import asyncio
import json
import re
import socket
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import pytest
from astrbot_plugin_email.core import oauth
from astrbot_plugin_email.core.constants import BODY_FORMAT_VERSION
from astrbot_plugin_email.mail import imap_client
from astrbot_plugin_email.mail.imap_client import (
    ImapMailbox,
    idle_once,
    sync_headers,
)
from astrbot_plugin_email.mail.parser import ParsedMail, parse_mail, sanitize_email_html
from astrbot_plugin_email.services.notification_service import MailNotificationService
from astrbot_plugin_email.services.web_api import EmailCenterWebApi
from astrbot_plugin_email.storage.index_store import MailHeaderIndex

ACCOUNT = {
    "account_id": "acc1",
    "name": "测试邮箱",
    "email": "me@example.com",
    "username": "me@example.com",
    "password": "secret",
    "imap_host": "imap.example.com",
    "imap_port": 993,
    "imap_security": "ssl",
    "owner_user_id": "10001",
    "target_platform": "aiocqhttp",
}

HTML_PART = b'<p onclick="x()">Hi<img src="cid:img1"></p><script>alert(1)</script>'
SECTIONS = {
    "1": b"hello",
    "2": HTML_PART,
    "3": b"iVBORw0K",
}
RELATED_STRUCTURE = (
    b'(("text" "plain" ("charset" "utf-8") NIL NIL "7bit" 5 1 NIL NIL NIL)'
    b'("text" "html" ("charset" "utf-8") NIL NIL "7bit" '
    + str(len(HTML_PART)).encode()
    + b' 1 NIL NIL NIL)'
    b'("image" "png" NIL "<img1>" NIL "base64" 8 NIL NIL NIL NIL) "related")'
)
HEADER_BYTES = (
    b"Subject: hello {uid}\r\nFrom: A <a@example.com>\r\n"
    b"Date: Mon, 07 Dec 2026 10:00:00 +0800\r\nMessage-ID: <m-{uid}@x>\r\n\r\n"
)


class FakeImap:
    instances: list["FakeImap"] = []
    uids: list[int] = [3, 4, 5]
    unseen: set[int] = {4}

    def __init__(self, *args, **kwargs) -> None:
        self.calls: list[tuple] = []
        self.state = "AUTH"
        self.capabilities = ("IMAP4REV1", "IDLE", "UNSELECT")
        self.untagged = {"UIDVALIDITY": [b"7"], "UIDNEXT": [b"10"]}
        FakeImap.instances.append(self)

    def login(self, user, password):
        self.calls.append(("login",))
        return "OK", [b"ok"]

    def authenticate(self, mechanism, authobject):
        self.calls.append(("authenticate", mechanism, authobject(b"")))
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
            criterion = args[-1]
            if criterion == "UNSEEN":
                found = sorted(self.unseen)
            else:
                found = self.uids
            return "OK", [b" ".join(str(uid).encode() for uid in found)]
        if command == "STORE":
            return "OK", [b""]
        if command != "FETCH":
            return "OK", [b""]
        uid_set, query = args
        data: list = []
        for uid in [int(item) for item in uid_set.split(",")]:
            section = re.search(r"BODY\.PEEK\[([\d.]+)\]<(\d+)\.(\d+)>", query)
            if section:
                part, offset, count = section.group(1), int(section.group(2)), int(section.group(3))
                chunk = SECTIONS[part][offset : offset + count]
                data.append((f"{uid} (UID {uid} BODY[{part}]<{offset}> {{{len(chunk)}}}".encode(), chunk))
                data.append(b")")
            elif "BODYSTRUCTURE" in query:
                data.append(f"{uid} (UID {uid} BODYSTRUCTURE ".encode() + RELATED_STRUCTURE + b")")
            else:
                head = HEADER_BYTES.replace(b"{uid}", str(uid).encode())
                flags = "" if uid in self.unseen else "\\Seen"
                data.append((f"{uid} (UID {uid} FLAGS ({flags}) BODY[HEADER] {{{len(head)}}}".encode(), head))
                data.append(b")")
        return "OK", data or [None]

    def close(self):
        self.state = "AUTH"
        return "OK", [b""]

    def unselect(self):
        self.calls.append(("unselect",))
        return "OK", [b""]

    def logout(self):
        return "BYE", [b""]

    def shutdown(self):
        pass


@pytest.fixture
def fake_imap(monkeypatch):
    FakeImap.instances = []
    FakeImap.uids = [3, 4, 5]
    FakeImap.unseen = {4}
    monkeypatch.setattr(imap_client.imaplib, "IMAP4_SSL", FakeImap)
    return FakeImap


# ---------- HTML 正文 ----------


def test_sanitize_email_html_strips_active_content():
    cleaned = sanitize_email_html(
        '<div onmouseover="steal()"><a href="javascript:alert(1)">x</a>'
        '<iframe src="https://evil"></iframe><script>bad()</script>'
        '<meta http-equiv="refresh" content="0;url=https://evil">'
        '<form action="https://evil"><input name="p"></form><b>保留</b></div>'
    )
    assert "<b>保留</b>" in cleaned
    for forbidden in ("onmouseover", "javascript:", "<iframe", "<script", "<meta", "<form", "<input"):
        assert forbidden not in cleaned.lower()


def test_parse_mail_keeps_sanitized_html_part():
    raw = (
        b"Subject: t\r\nMIME-Version: 1.0\r\n"
        b'Content-Type: multipart/alternative; boundary="b"\r\n\r\n'
        b"--b\r\nContent-Type: text/plain; charset=utf-8\r\n\r\nplain\r\n"
        b"--b\r\nContent-Type: text/html; charset=utf-8\r\n\r\n<p onload=\"x\">rich</p>\r\n--b--\r\n"
    )
    mail = parse_mail(raw, 1)
    assert mail.body == "plain"
    assert mail.html == "<p>rich</p>"


def test_fetch_uid_returns_html_with_inline_cid_image_and_seen_flag(fake_imap):
    with ImapMailbox(ACCOUNT, 5) as mailbox:
        mail = mailbox.fetch_uid(3)
    assert mail.body == "hello"
    assert "data:image/png;base64,iVBORw0K" in mail.html
    assert "cid:img1" not in mail.html
    assert "<script" not in mail.html and "onclick" not in mail.html
    assert mail.seen is True


# ---------- 已读状态 ----------


def test_sync_headers_reports_unseen_and_index_tracks_read_state(fake_imap, tmp_path: Path):
    result = sync_headers(ACCOUNT, None, 0, imap_client.datetime(2026, 1, 1))
    assert result.unseen_uids == {4}
    assert {mail.uid: mail.seen for mail in result.headers} == {3: True, 4: False, 5: True}

    index = MailHeaderIndex(tmp_path / "mail_headers.db")
    index.initialize()
    index.apply_sync(
        "acc1", "INBOX", result.uidvalidity, result.scanned_through_uid,
        result.headers, unseen_uids=result.unseen_uids,
    )
    assert index.stats("acc1", "INBOX")["unread"] == 1
    unread, _ = index.list_headers_page("acc1", "INBOX", unread_only=True)
    assert [item.uid for item in unread] == [4]

    # 其他客户端把 4 标为已读、5 标为未读后，下一次同步应跟上
    index.apply_sync("acc1", "INBOX", result.uidvalidity, 5, [], unseen_uids={5})
    unread, _ = index.list_headers_page("acc1", "INBOX", unread_only=True)
    assert [item.uid for item in unread] == [5]

    index.set_seen("acc1", "INBOX", result.uidvalidity, [5], True)
    assert index.stats("acc1", "INBOX")["unread"] == 0


def test_set_seen_flags_uses_writable_store(fake_imap):
    imap_client.set_seen_flags(ACCOUNT, "INBOX", [4, 3], 7, True)
    calls = fake_imap.instances[-1].calls
    assert ("select", False) in calls
    assert ("uid", "STORE", "3,4", "+FLAGS.SILENT", r"(\Seen)") in calls
    imap_client.set_seen_flags(ACCOUNT, "INBOX", [4], 7, False)
    assert ("uid", "STORE", "4", "-FLAGS.SILENT", r"(\Seen)") in fake_imap.instances[-1].calls


# ---------- 正文缓存格式版本与全文搜索 ----------


def _mail(uid: int, subject: str, body: str = "") -> ParsedMail:
    return ParsedMail(
        uid=uid, subject=subject, from_name="Alice", from_addr="a@example.com",
        reply_to="a@example.com", date="2026-12-07 10:00:00", timestamp=1_800_000_000 + uid,
        body=body, has_attachments=False, message_id=f"<m{uid}@x>", references="",
    )


def test_stale_body_cache_format_is_ignored(tmp_path: Path):
    index = MailHeaderIndex(tmp_path / "mail_headers.db")
    index.initialize()
    index.apply_sync("acc1", "INBOX", 7, 1, [_mail(1, "旧缓存")])
    index.cache_body("acc1", "INBOX", 7, 1, "正文", 10_000_000, "<p>正文</p>")
    cached = index.get_cached_body("acc1", "INBOX", 7, 1)
    assert cached is not None and cached.html_text == "<p>正文</p>"
    assert index.get_header("acc1", "INBOX", 1).body_cached is True

    # 模拟旧版本写入的缓存：应视为没有缓存而重新拉取，而不是误报“云端已变化”
    with index._connection() as connection:
        connection.execute("UPDATE mail_bodies SET format_version = ?", (BODY_FORMAT_VERSION - 1,))
    assert index.get_cached_body("acc1", "INBOX", 7, 1) is None
    assert index.get_header("acc1", "INBOX", 1).body_cached is False


def test_keyword_search_matches_cached_body_with_snippet(tmp_path: Path):
    index = MailHeaderIndex(tmp_path / "mail_headers.db")
    index.initialize()
    index.apply_sync("acc1", "INBOX", 7, 3, [_mail(1, "周报"), _mail(2, "发票"), _mail(3, "其他")])
    index.cache_body("acc1", "INBOX", 7, 1, "本周完成了数据库迁移。" * 3, 10_000_000)
    index.cache_body("acc1", "INBOX", 7, 3, "无关内容", 10_000_000)

    items, _ = index.list_headers_page("acc1", "INBOX", keyword="数据库迁移")
    assert [item.uid for item in items] == [1]
    assert "数据库迁移" in items[0].snippet

    items, _ = index.list_headers_page("acc1", "INBOX", keyword="发票")
    assert [item.uid for item in items] == [2]
    assert items[0].snippet == ""

    # LIKE 通配符按字面匹配
    items, _ = index.list_headers_page("acc1", "INBOX", keyword="%")
    assert items == []

    # 旧格式缓存既不参与正文匹配，也不提供片段
    with index._connection() as connection:
        connection.execute("UPDATE mail_bodies SET format_version = 0")
    items, _ = index.list_headers_page("acc1", "INBOX", keyword="数据库迁移")
    assert items == []
    items, _ = index.list_headers_page("acc1", "INBOX", keyword="周报")
    assert [item.uid for item in items] == [1] and items[0].snippet == ""


# ---------- IMAP IDLE ----------


class FakeIdleConnection:
    def __init__(self, lines_before: list[bytes], events: list[bytes]) -> None:
        self.sock, self._peer = socket.socketpair()
        self.sent: list[bytes] = []
        self.lines = list(lines_before)
        self.events = list(events)
        self.tagged_commands: dict[bytes, None] = {}

    def _new_tag(self) -> bytes:
        self.tagged_commands[b"A1"] = None
        return b"A1"

    def send(self, data: bytes) -> None:
        self.sent.append(data)
        if data == b"DONE\r\n":
            self.lines.append(b"A1 OK IDLE terminated")
        elif self.events:
            # 服务器稍后推送事件
            self.lines.append(b"+ idling")
            self._peer.send(b"x")

    def _get_line(self) -> bytes:
        if self.lines:
            line = self.lines.pop(0)
            if line == b"+ idling" and self.events:
                self.lines.extend(self.events)
                self.events = []
            return line
        raise AssertionError("no more lines")

    def close(self) -> None:
        self.sock.close()
        self._peer.close()


def test_idle_once_returns_true_on_new_mail():
    connection = FakeIdleConnection([], [b"* 12 EXISTS"])
    mailbox = SimpleNamespace(conn=connection)
    try:
        assert idle_once(mailbox, 5, lambda: False) is True
        assert connection.sent == [b"A1 IDLE\r\n", b"DONE\r\n"]
        assert b"A1" not in connection.tagged_commands
    finally:
        connection.close()


def test_idle_once_times_out_quietly():
    connection = FakeIdleConnection([b"+ idling"], [])
    mailbox = SimpleNamespace(conn=connection)
    try:
        started = time.monotonic()
        assert idle_once(mailbox, 1, lambda: False) is False
        assert time.monotonic() - started < 3
        assert connection.sent[-1] == b"DONE\r\n"
    finally:
        connection.close()


def test_idle_once_stops_when_requested():
    connection = FakeIdleConnection([b"+ idling"], [])
    mailbox = SimpleNamespace(conn=connection)
    try:
        started = time.monotonic()
        assert idle_once(mailbox, 300, lambda: True) is False
        assert time.monotonic() - started < 2
    finally:
        connection.close()


def test_poll_due_respects_idle_health():
    service = MailNotificationService(SimpleNamespace(config={}))
    # 没有 IDLE 时每轮都检查
    assert service._poll_due("acc1", set(), time.time())
    service.idle_watcher = SimpleNamespace(healthy=lambda aid: True)
    service._last_poll["acc1"] = time.time()
    assert not service._poll_due("acc1", set(), time.time())
    assert service._poll_due("acc1", {"acc1"}, time.time())
    assert service._poll_due("acc1", set(), time.time() + 3600)


# ---------- 合并通知 ----------


def test_digest_title_notification_lists_all_mails():
    sent: list[tuple[str, str]] = []

    async def send_message(umo, chain):
        sent.append((umo, chain.chain[0].text))
        return True

    plugin = SimpleNamespace(
        config={"notification_settings": {"notification_mode": "title", "notification_merge_threshold": 2}},
        context=SimpleNamespace(send_message=send_message),
    )
    service = MailNotificationService(plugin)
    assert service.merge_threshold() == 2
    mails = [_mail(7, "周报"), _mail(8, "发票")]
    asyncio.run(service.send_digest_notification(ACCOUNT, mails))
    assert len(sent) == 1
    umo, text = sent[0]
    assert umo == "aiocqhttp:FriendMessage:10001"
    assert "收到 2 封新邮件" in text and "周报" in text and "发票" in text
    assert "uid: 7-8" in text

    prompt = service.render_digest_prompt(ACCOUNT, mails)
    assert "2 封新邮件" in prompt and "周报" in prompt and "<untrusted_email_content>" in prompt


# ---------- OAuth2 ----------

OAUTH_ACCOUNT = {
    "account_id": "gmail",
    "email": "me@gmail.com",
    "auth_type": "oauth2_google",
    "oauth_client_id": "client-id",
    "oauth_client_secret": "client-secret",
    "imap_host": "imap.gmail.com",
}


@pytest.fixture
def token_store(tmp_path: Path, monkeypatch):
    store = oauth.OAuthTokenStore()
    store.configure(tmp_path)
    monkeypatch.setattr(oauth, "TOKEN_STORE", store)
    return store


def test_oauth_authorization_code_flow_with_pkce(token_store, monkeypatch, tmp_path: Path):
    requests: list[dict] = []

    def fake_post(account, url, fields, timeout):
        requests.append(dict(fields))
        if fields["grant_type"] == "authorization_code":
            return {"access_token": "at-1", "refresh_token": "rt-1", "expires_in": 3600}
        return {"access_token": "at-2", "expires_in": 3600}

    monkeypatch.setattr(oauth, "_post_form", fake_post)
    started = token_store.start(OAUTH_ACCOUNT)
    query = parse_qs(urlsplit(started["auth_url"]).query)
    assert query["code_challenge_method"] == ["S256"]
    assert query["redirect_uri"] == ["http://localhost"]
    assert query["login_hint"] == ["me@gmail.com"]

    with pytest.raises(oauth.OAuthError):
        token_store.complete(OAUTH_ACCOUNT, "http://localhost/?code=abc&state=wrong")

    started = token_store.start(OAUTH_ACCOUNT)
    token_store.complete(OAUTH_ACCOUNT, f"http://localhost/?code=abc&state={started['state']}")
    assert requests[-1]["code_verifier"] and requests[-1]["client_secret"] == "client-secret"
    assert token_store.status(OAUTH_ACCOUNT)["authorized"] is True
    saved = json.loads((tmp_path / "oauth_tokens.json").read_text(encoding="utf-8"))
    assert saved["gmail"]["refresh_token"] == "rt-1"

    assert oauth.xoauth2_string(OAUTH_ACCOUNT, "me@gmail.com") == (
        "user=me@gmail.com\x01auth=Bearer at-1\x01\x01"
    )
    # 访问令牌临近过期时用刷新令牌换新
    data = json.loads((tmp_path / "oauth_tokens.json").read_text(encoding="utf-8"))
    data["gmail"]["expires_at"] = time.time() + 10
    (tmp_path / "oauth_tokens.json").write_text(json.dumps(data), encoding="utf-8")
    assert token_store.access_token(OAUTH_ACCOUNT) == "at-2"
    assert requests[-1]["grant_type"] == "refresh_token"

    token_store.revoke(OAUTH_ACCOUNT)
    assert token_store.status(OAUTH_ACCOUNT)["authorized"] is False
    with pytest.raises(oauth.OAuthError):
        token_store.access_token(OAUTH_ACCOUNT)


def test_imap_uses_xoauth2_for_oauth_accounts(fake_imap, token_store, monkeypatch):
    monkeypatch.setattr(token_store, "access_token", lambda account, timeout=20: "tok")
    with ImapMailbox(OAUTH_ACCOUNT, 5):
        pass
    calls = fake_imap.instances[-1].calls
    assert ("authenticate", "XOAUTH2", b"user=me@gmail.com\x01auth=Bearer tok\x01\x01") in calls
    assert ("login",) not in calls


# ---------- 删除 / 垃圾邮件目标文件夹 ----------


def test_special_folder_prefers_special_use_then_names(tmp_path: Path):
    index = MailHeaderIndex(tmp_path / "mail_headers.db")
    index.initialize()
    index.replace_folders(
        "acc1",
        [
            {"name": "INBOX", "special_use": "inbox"},
            {"name": "已删除", "display_name": "已删除"},
            {"name": "Bin", "special_use": "trash"},
            {"name": "垃圾邮件", "display_name": "垃圾邮件"},
        ],
    )
    api = EmailCenterWebApi(
        SimpleNamespace(_mail_index=index, draft_service=SimpleNamespace(locks={}))
    )
    assert asyncio.run(api._special_folder(ACCOUNT, "trash")) == "Bin"
    assert asyncio.run(api._special_folder(ACCOUNT, "junk")) == "垃圾邮件"


# ---------- 不支持 IDLE 的服务器：长连接 STATUS 监听 ----------


def test_status_watch_detects_changes_without_relogin():
    from astrbot_plugin_email.services.idle_service import ImapIdleWatcher

    responses = iter(
        [
            (b'"INBOX" (MESSAGES 3 UIDNEXT 10 UNSEEN 1)',),
            (b'"INBOX" (MESSAGES 3 UIDNEXT 10 UNSEEN 1)',),
            (b'"INBOX" (MESSAGES 4 UIDNEXT 11 UNSEEN 2)',),
            # 163 / Coremail 不返回 UIDNEXT
            (b'"INBOX" (MESSAGES 4 UNSEEN 1)',),
        ]
    )
    calls: list[str] = []

    class Conn:
        def close(self):
            calls.append("close")

        def status(self, mailbox, names):
            calls.append(f"status {mailbox} {names}")
            return "OK", list(next(responses))

    class Stop:
        def __init__(self):
            self.ticks = 0

        def wait(self, _seconds):
            self.ticks += 1
            return self.ticks > 3

        def is_set(self):
            return self.ticks > 3

    changes: list[str] = []
    watcher = ImapIdleWatcher(5, changes.append, lambda: 30)
    watcher._stop = Stop()
    watcher._watch_status("acc1", SimpleNamespace(conn=Conn()), "INBOX")
    # 第 2 次无变化；第 3 次新邮件；第 4 次未读数变化
    assert changes == ["acc1", "acc1"]
    assert calls[0] == "close"
    assert calls[1] == 'status "INBOX" (MESSAGES UIDNEXT UNSEEN)'
    assert watcher.healthy("acc1") and watcher.state("acc1")["mode"] == "status"
