from __future__ import annotations

import asyncio
import base64
import inspect
import json
import os
import re
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any

from astrbot.api import logger
from astrbot.api.web import FileResponse, JSONResponse, request

from ..core.accounts import (
    account_display_name,
    account_folder,
    account_key,
    all_accounts,
    validate_account,
)
from ..core.config import config_get, one_line, safe_int
from ..core.constants import (
    ASSET_VERSION,
    DEFAULT_VERIFICATION_COOLDOWN_MINUTES,
    LOG_PREFIX,
    PAGE_API_PREFIX,
    PLUGIN_VERSION,
)
from ..core.oauth import TOKEN_STORE, auth_type, is_oauth
from ..mail.imap_client import (
    MailFolder,
    MailNotFoundError,
    set_seen_flags,
    test_imap,
    transfer_message,
)
from ..mail.imap_client import (
    create_folder as imap_create_folder,
)
from ..mail.smtp_client import build_draft_message, test_smtp
from ..storage.index_store import attachment_storage_lock
from ..storage.models import IndexedMailHeader, MailDraft

_DRAFT_STATUSES = {
    "editing",
    "pending_review",
    "approved",
    "sending",
    "sent",
    "failed",
    "cancelled",
}
_VERIFICATION_CACHE_MAX_ITEMS = 512


class _AttachmentDownload(FileResponse):
    """在 ASGI 文件传输结束或断开前保持附件缓存租约。"""

    def __init__(self, store: Any, record: Any) -> None:
        self.store = store
        self.record = record
        super().__init__(
            record.path,
            filename=record.filename,
            media_type="application/octet-stream",
            headers={
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )

    async def __call__(self, scope, receive, send) -> None:
        lease = self.store.lease((self.record.attachment_id,), self.record.account_id)
        acquisition = asyncio.create_task(asyncio.to_thread(lease.__enter__))
        try:
            records = await asyncio.shield(acquisition)
        except asyncio.CancelledError:
            try:
                await acquisition
            except Exception:
                pass
            else:
                await asyncio.to_thread(lease.__exit__, None, None, None)
            raise
        except (ValueError, OSError, KeyError, RuntimeError) as exc:
            response = JSONResponse(
                {"status": "error", "message": one_line(exc, 240)}, status_code=404
            )
            await response(scope, receive, send)
            return
        try:
            self.path = records[0].path
            await super().__call__(scope, receive, send)
        finally:
            await asyncio.to_thread(lease.__exit__, None, None, None)


class EmailCenterWebApi:
    """基于 AstrBot v4.30 astrbot.api.web 的邮件中心独立页面后端 API。"""

    def __init__(self, plugin: Any) -> None:
        self.plugin = plugin
        self._draft_send_locks = plugin.draft_service.locks
        self._detail_tasks: dict[str, asyncio.Task] = {}
        self._verification_cache: dict[str, tuple[float, dict[str, Any]]] = {}

    def register_routes(self) -> None:
        register = self.plugin.context.register_web_api
        routes = [
            ("/overview", self.get_overview, ["GET"], "Mail Center overview"),
            ("/accounts", self.list_accounts, ["GET"], "Mail Center accounts"),
            ("/accounts/test", self.test_account, ["POST"], "Mail Center test IMAP/SMTP"),
            ("/messages", self.list_messages, ["GET"], "Mail Center messages"),
            ("/message", self.get_message, ["GET"], "Mail Center message detail"),
            ("/message/cached", self.get_cached_message, ["GET"], "Mail Center cached message"),
            ("/message/verify", self.verify_message, ["POST"], "Mail Center verify message"),
            ("/message/attachments", self.list_message_attachments, ["GET"], "Mail Center message attachments"),
            ("/message/attachment/download", self.download_message_attachment, ["GET"], "Mail Center download attachment"),
            ("/message/attachment/stage", self.stage_message_attachment, ["POST"], "Mail Center stage attachment for forwarding"),
            ("/attachments/upload/<account_id>/<draft_id>/<revision>", self.upload_attachment, ["POST"], "Mail Center upload draft attachment"),
            ("/attachments/download", self.download_attachment, ["GET"], "Mail Center download saved attachment"),
            ("/folders", self.list_folders, ["GET"], "Mail Center folders"),
            ("/folders/refresh", self.refresh_folders, ["POST"], "Mail Center refresh folders"),
            ("/folders/create", self.create_folder, ["POST"], "Mail Center create folder"),
            ("/messages/copy", self.copy_message, ["POST"], "Mail Center copy message"),
            ("/messages/move", self.move_message, ["POST"], "Mail Center move message"),
            ("/messages/mark_read", self.mark_read, ["POST"], "Mail Center mark read/unread"),
            ("/messages/trash", self.trash_message, ["POST"], "Mail Center move message to trash"),
            ("/messages/spam", self.spam_message, ["POST"], "Mail Center move message to junk"),
            ("/oauth/start", self.oauth_start, ["POST"], "Mail Center OAuth start"),
            ("/oauth/complete", self.oauth_complete, ["POST"], "Mail Center OAuth complete"),
            ("/oauth/revoke", self.oauth_revoke, ["POST"], "Mail Center OAuth revoke"),
            ("/sync", self.sync_accounts, ["POST"], "Mail Center index sync"),
            ("/drafts", self.list_drafts, ["GET"], "Mail Center drafts"),
            ("/draft", self.get_draft, ["GET"], "Mail Center draft detail"),
            ("/drafts/create", self.create_draft, ["POST"], "Mail Center create draft"),
            ("/drafts/update", self.update_draft, ["POST"], "Mail Center update draft"),
            ("/drafts/approve", self.approve_draft, ["POST"], "Mail Center approve draft"),
            ("/drafts/delete", self.delete_draft, ["POST"], "Mail Center delete draft"),
            ("/drafts/send", self.send_draft, ["POST"], "Mail Center send approved draft"),
            ("/drafts/quick_send", self.quick_send_draft, ["POST"], "Mail Center direct send user draft"),
        ]
        for path, handler, methods, description in routes:
            register(f"{PAGE_API_PREFIX}{path}", handler, methods, description)

    @staticmethod
    def _ok(data: Any = None) -> dict[str, Any]:
        return {"status": "ok", "data": data, "ts": int(time.time())}

    @staticmethod
    def _error(message: Any) -> dict[str, Any]:
        if isinstance(message, BaseException) and message.args:
            message = message.args[0]
        return {
            "status": "error",
            "message": one_line(message, 300) or "请求失败。",
            "ts": int(time.time()),
        }

    @staticmethod
    def _require_auth() -> None:
        if request is None:
            return
        if hasattr(request, "username"):
            actor = getattr(request, "username", None)
            if actor is not None and not str(actor).strip():
                raise PermissionError("请先登录 AstrBot 管理面板。")

    @staticmethod
    def _query() -> Any:
        if request is None:
            return {}
        query = getattr(request, "query", None)
        return query if query is not None else getattr(request, "args", {})

    @staticmethod
    async def _json_payload() -> dict[str, Any]:
        if request is None:
            return {}
        json_method = getattr(request, "json", None)
        if callable(json_method):
            try:
                payload = await json_method(default={})
            except TypeError:
                payload = await json_method()
        else:
            get_json = getattr(request, "get_json", None)
            payload = await get_json(silent=True) if callable(get_json) else {}
        return payload if isinstance(payload, dict) else {}

    def _require_index(self):
        index = self.plugin._mail_index
        if index is None:
            raise RuntimeError("本地邮件索引未启用或初始化失败，邮件中心暂不可用。")
        return index

    @staticmethod
    def _message_key(account: dict[str, Any], folder: str, uid: int) -> str:
        return f"{account_key(account)}:{folder}:{int(uid)}"

    @staticmethod
    def _verification_cooldown_seconds() -> float:
        return float(DEFAULT_VERIFICATION_COOLDOWN_MINUTES * 60)

    async def _fetch_detail_shared(
        self, account: dict[str, Any], folder: str, uid: int
    ):
        key = self._message_key(account, folder, uid)
        task = self._detail_tasks.get(key)
        if task is None or task.done():
            task = asyncio.create_task(
                self.plugin.sync_service.fetch_remote_detail(account, uid, folder),
                name=f"email_web_detail:{key}",
            )
            self._detail_tasks[key] = task

            def cleanup(done: asyncio.Task) -> None:
                if self._detail_tasks.get(key) is done:
                    self._detail_tasks.pop(key, None)
                if done.cancelled():
                    return
                done.exception()

            task.add_done_callback(cleanup)
        try:
            return await asyncio.shield(task)
        finally:
            if task.done() and self._detail_tasks.get(key) is task:
                self._detail_tasks.pop(key, None)

    def _recent_verification(self, key: str) -> dict[str, Any] | None:
        cached = self._verification_cache.get(key)
        if cached is None:
            return None
        cached_at, result = cached
        if time.monotonic() - cached_at >= self._verification_cooldown_seconds():
            self._verification_cache.pop(key, None)
            return None
        return dict(result, verification_cached=True)

    def _cache_verification(self, key: str, result: dict[str, Any]) -> None:
        now = time.monotonic()
        cooldown = self._verification_cooldown_seconds()
        if len(self._verification_cache) >= _VERIFICATION_CACHE_MAX_ITEMS:
            expired = [
                item_key
                for item_key, (cached_at, _result) in self._verification_cache.items()
                if now - cached_at >= cooldown
            ]
            for item_key in expired:
                self._verification_cache.pop(item_key, None)
            while len(self._verification_cache) >= _VERIFICATION_CACHE_MAX_ITEMS:
                self._verification_cache.pop(next(iter(self._verification_cache)))
        self._verification_cache[key] = (now, dict(result))

    def _resolve_account(
        self, account_id: Any, *, capability: str | None = None
    ) -> dict[str, Any]:
        wanted = one_line(account_id, 80)
        if not wanted:
            raise ValueError("缺少账户 ID。")
        accounts = all_accounts(self.plugin.config)
        matches = [item for item in accounts if account_key(item) == wanted]
        if len(matches) != 1:
            raise KeyError(f"未找到唯一邮箱账户：{wanted}")
        account = matches[0]
        validation_error = validate_account(account, accounts)
        if validation_error:
            raise ValueError(validation_error)
        if not account.get("enabled", True):
            raise PermissionError("该邮箱账户已关闭。")
        capability_default = False if capability == "organize_enabled" else True
        if capability and not account.get(capability, capability_default):
            labels = {
                "query_enabled": "查询",
                "send_enabled": "发送",
                "receive_enabled": "接收",
                "organize_enabled": "整理",
            }
            raise PermissionError(
                f"该邮箱的{labels.get(capability, capability)}功能已关闭。"
            )
        return account

    def _account_payload(self, account: dict[str, Any]) -> dict[str, Any]:
        aid = account_key(account)
        folder = account_folder(account)
        status = self.plugin._status.get(aid, {})
        payload: dict[str, Any] = {
            "account_id": aid,
            "name": account_display_name(account),
            "email": one_line(account.get("email"), 160),
            "folder": folder,
            "enabled": bool(account.get("enabled", True)),
            "receive_enabled": bool(account.get("receive_enabled", True)),
            "query_enabled": bool(account.get("query_enabled", True)),
            "send_enabled": bool(account.get("send_enabled", True)),
            "organize_enabled": bool(account.get("organize_enabled", False)),
            "proxy_type": one_line(account.get("proxy_type") or "none", 20).lower(),
            "runtime_status": {
                "ok": status.get("ok"),
                "detail": one_line(status.get("detail"), 180),
                "checked_at": one_line(status.get("checked_at"), 32),
                **{
                    key: status.get(key)
                    for key in (
                        "last_success_at",
                        "consecutive_failures",
                        "next_retry_at",
                        "last_poll_duration_ms",
                        "notification_delivered",
                        "notification_failed",
                        "last_notification_at",
                        "last_imap_duration_ms",
                        "last_smtp_duration_ms",
                        "notification_scheduled",
                        "last_error_type",
                        "body_cache_hits",
                        "body_cache_misses",
                    )
                },
            },
            "sync_warning": one_line(self.plugin._index_warnings.get(aid, ""), 180),
            "auth_type": auth_type(account),
            "oauth": TOKEN_STORE.status(account) if is_oauth(account) else None,
            "idle": self.plugin.notification_service.idle_state(aid),
        }
        index = self.plugin._mail_index
        payload["index"] = index.stats(aid, folder) if index is not None else None
        return payload

    def _enabled_accounts(self) -> list[dict[str, Any]]:
        return [
            item
            for item in all_accounts(self.plugin.config)
            if item.get("enabled", True)
        ]

    async def get_overview(self) -> dict[str, Any]:
        try:
            self._require_auth()
            accounts = await asyncio.gather(
                *[
                    asyncio.to_thread(self._account_payload, account)
                    for account in self._enabled_accounts()
                ]
            )
            return self._ok(
                {
                    "plugin": {
                        "version": PLUGIN_VERSION,
                        "asset_version": ASSET_VERSION,
                        "index_enabled": self.plugin._mail_index is not None,
                        "body_cache_mode": str(
                            config_get(self.plugin.config, "body_cache_mode")
                            or "on_demand"
                        ),
                        "notification_mode": self.plugin.notification_service.notification_mode(),
                        "llm_write_enabled": bool(
                            config_get(
                                self.plugin.config, "llm_mail_write_enabled", False
                            )
                        ),
                    },
                    "accounts": accounts,
                    "attachment_cache": (
                        await asyncio.to_thread(self.plugin._attachment_store().stats)
                        if self.plugin._mail_index is not None
                        else None
                    ),
                }
            )
        except Exception as exc:
            logger.warning("%s 获取邮件中心总览失败: %s", LOG_PREFIX, one_line(exc))
            return self._error(exc)

    async def list_accounts(self) -> dict[str, Any]:
        return await self.get_overview()

    async def test_account(self) -> dict[str, Any]:
        try:
            self._require_auth()
            payload = await self._json_payload()
            account = self._resolve_account(payload.get("account_id"))
            timeout = self.plugin.sync_service.timeout()
            result: dict[str, Any] = {
                "account_id": account_key(account),
                "imap": {"tested": False, "ok": None, "message": "IMAP 接收与查询均已关闭"},
                "smtp": {"tested": False, "ok": None, "message": "SMTP 发送已关闭"},
            }
            if account.get("receive_enabled", True) or account.get("query_enabled", True):
                result["imap"]["tested"] = True
                try:
                    await asyncio.to_thread(test_imap, account, timeout)
                    result["imap"].update(ok=True, message="IMAP 登录成功")
                except Exception as exc:
                    result["imap"].update(ok=False, message=one_line(exc, 200))
            if account.get("send_enabled", True):
                result["smtp"]["tested"] = True
                try:
                    await asyncio.to_thread(test_smtp, account, timeout)
                    result["smtp"].update(ok=True, message="SMTP 登录成功")
                except Exception as exc:
                    result["smtp"].update(ok=False, message=one_line(exc, 200))
            self.plugin._log_mail_operation("web_test", account)
            return self._ok(result)
        except Exception as exc:
            return self._error(exc)

    async def _attachment_message_args(self, source: Any | None = None):
        query = source if source is not None else self._query()
        account = self._resolve_account(
            query.get("account_id"), capability="query_enabled"
        )
        folder = await self._folder(account, query.get("folder"))
        try:
            uid = int(query.get("uid", 0))
        except (TypeError, ValueError):
            uid = 0
        if uid <= 0:
            raise ValueError("邮件 UID 必须是正整数。")
        return account, folder, uid

    async def list_message_attachments(self):
        try:
            self._require_auth()
            account, folder, uid = await self._attachment_message_args()
            items = await self.plugin.sync_service.list_mail_attachments(
                account, uid, folder
            )
            return self._ok({"items": items})
        except Exception as exc:
            return self._error(exc)

    async def download_message_attachment(self):
        try:
            self._require_auth()
            account, folder, uid = await self._attachment_message_args()
            part_id = str(self._query().get("part_id") or "")
            if not part_id or len(part_id) > 128:
                raise ValueError("缺少有效的附件标识。")
            record = await self.plugin.sync_service.download_mail_attachment(
                account, uid, part_id, folder
            )
            return _AttachmentDownload(self.plugin._attachment_store(), record)
        except Exception as exc:
            return JSONResponse(self._error(exc), status_code=400)

    async def stage_message_attachment(self):
        """将原邮件附件缓存到受控附件存储，便于在转发或新草稿中引用。"""
        try:
            self._require_auth()
            payload = await self._json_payload()
            account, folder, uid = await self._attachment_message_args(payload)
            part_id = str(payload.get("part_id") or "")
            if not part_id or len(part_id) > 128:
                raise ValueError("缺少有效的附件标识。")
            record = await self.plugin.sync_service.download_mail_attachment(
                account, uid, part_id, folder
            )
            return self._ok(record.payload())
        except Exception as exc:
            return self._error(exc)

    async def download_attachment(self):
        try:
            self._require_auth()
            account = self._resolve_account(self._query().get("account_id"))
            store = self.plugin._attachment_store()
            record = await asyncio.to_thread(
                store.get,
                str(self._query().get("attachment_id") or ""),
                account_key(account),
            )
            return _AttachmentDownload(store, record)
        except Exception as exc:
            return JSONResponse(self._error(exc), status_code=400)

    async def upload_attachment(self, account_id: str, draft_id: str, revision: str):
        try:
            self._require_auth()
            account = self._resolve_account(account_id, capability="send_enabled")
            index = self._require_index()
            expected_revision = int(revision)
            files = request.files() if callable(request.files) else request.files
            if inspect.isawaitable(files):
                files = await files
            upload = files.get("file")
            if upload is None:
                raise ValueError("请选择要添加的文件。")
            raw = getattr(upload, "_upload_file", upload)
            stream = getattr(raw, "file", None) or getattr(raw, "stream", None)
            if stream is None:
                raise RuntimeError("当前 AstrBot 不支持流式附件上传，请升级宿主。")

            def writer(path: Path, max_bytes: int):
                stream.seek(0)
                written = 0
                with os.fdopen(
                    os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb"
                ) as output:
                    while chunk := stream.read(64 * 1024):
                        written += len(chunk)
                        if written > max_bytes:
                            raise ValueError("附件缓存容量不足，请释放空间或调整总容量。")
                        output.write(chunk)

            def attach_to_draft():
                with attachment_storage_lock(index.path):
                    draft = index.get_draft(draft_id)
                    if draft is None or draft.account_id != account_key(account):
                        raise ValueError("草稿不存在或不属于当前账户。")
                    if draft.status in {"sending", "sent", "cancelled"}:
                        raise ValueError("当前草稿不能添加附件。")
                    if draft.revision != expected_revision:
                        raise ValueError("草稿已被其他操作修改，请刷新后重试。")
                    record = self.plugin._attachment_store().receive_file(
                        draft.account_id,
                        writer,
                        filename=str(upload.filename or "attachment"),
                        content_type=str(
                            upload.content_type or "application/octet-stream"
                        ),
                        expected_size=(
                            int(raw.size)
                            if isinstance(getattr(raw, "size", None), int)
                            else None
                        ),
                    )
                    return index.update_draft(
                        draft_id,
                        expected_revision,
                        attachment_ids=(*draft.attachment_ids, record.attachment_id),
                        status="editing",
                        last_error="",
                    )

            lock = self._draft_send_locks.setdefault(draft_id, asyncio.Lock())
            async with lock:
                operation = asyncio.create_task(asyncio.to_thread(attach_to_draft))
                try:
                    updated = await asyncio.shield(operation)
                except asyncio.CancelledError:
                    await operation
                    raise
            return self._ok(await asyncio.to_thread(self._draft_payload, updated))
        except Exception as exc:
            return self._error(exc)

    @staticmethod
    def _encode_cursor(item: IndexedMailHeader) -> str:
        raw = json.dumps([item.date_ts, item.uid], separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    @staticmethod
    def _decode_cursor(value: Any) -> tuple[float, int] | None:
        text = str(value or "").strip()
        if not text:
            return None
        if len(text) > 256:
            raise ValueError("分页游标无效。")
        try:
            raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
            decoded = json.loads(raw.decode())
            if not isinstance(decoded, list) or len(decoded) != 2:
                raise ValueError
            return float(decoded[0]), int(decoded[1])
        except (ValueError, TypeError, json.JSONDecodeError) as exc:
            raise ValueError("分页游标无效。") from exc

    @staticmethod
    def _header_payload(item: IndexedMailHeader) -> dict[str, Any]:
        return asdict(item)

    async def _refresh_account_folders(self, account: dict[str, Any]):
        index = self._require_index()
        await self.plugin.sync_service.refresh_folder_catalog(account, force=True)
        return await asyncio.to_thread(index.list_folders, account_key(account))

    async def _folder(self, account: dict[str, Any], value: Any) -> str:
        wanted = one_line(value, 512) or account_folder(account)
        index = self._require_index()
        folders = await asyncio.to_thread(index.list_folders, account_key(account))
        if not folders and wanted == account_folder(account):
            return wanted
        if not folders:
            folders = await self._refresh_account_folders(account)
        match = next(
            (item for item in folders if item.name == wanted and item.selectable), None
        )
        if match is None and wanted == account_folder(account):
            return wanted
        if match is None:
            raise ValueError("文件夹不存在、不可选择，或本地文件夹清单尚未刷新。")
        return match.name

    @staticmethod
    def _folder_payload(folder, stats=None) -> dict[str, Any]:
        payload = asdict(folder)
        payload["stats"] = stats
        return payload

    async def list_folders(self) -> dict[str, Any]:
        try:
            self._require_auth()
            account = self._resolve_account(
                self._query().get("account_id"), capability="query_enabled"
            )
            index = self._require_index()
            aid = account_key(account)
            folders = await asyncio.to_thread(index.list_folders, aid)
            warning = ""
            if not folders:
                try:
                    folders = await self._refresh_account_folders(account)
                except Exception as exc:
                    warning = (
                        f"文件夹清单刷新失败，暂时只显示主文件夹：{one_line(exc, 160)}"
                    )
                    primary = account_folder(account)
                    folders = [
                        MailFolder(
                            primary,
                            primary,
                            "/",
                            (),
                            True,
                            "inbox" if primary.upper() == "INBOX" else "",
                        )
                    ]
            items = []
            for folder in folders:
                stats = await asyncio.to_thread(index.stats, aid, folder.name)
                items.append(self._folder_payload(folder, stats))
            return self._ok(
                {
                    "items": items,
                    "primary_folder": account_folder(account),
                    "warning": warning,
                }
            )
        except Exception as exc:
            return self._error(exc)

    async def refresh_folders(self) -> dict[str, Any]:
        try:
            self._require_auth()
            payload = await self._json_payload()
            account = self._resolve_account(
                payload.get("account_id"), capability="query_enabled"
            )
            folders = await self._refresh_account_folders(account)
            index = self._require_index()
            aid = account_key(account)
            items = []
            for folder in folders:
                stats = await asyncio.to_thread(index.stats, aid, folder.name)
                items.append(self._folder_payload(folder, stats))
            return self._ok({"items": items})
        except Exception as exc:
            return self._error(exc)

    async def create_folder(self) -> dict[str, Any]:
        try:
            self._require_auth()
            payload = await self._json_payload()
            account = self._resolve_account(
                payload.get("account_id"), capability="organize_enabled"
            )
            name = str(payload.get("name") or "").strip()
            await asyncio.to_thread(
                imap_create_folder, account, name, self.plugin.sync_service.timeout()
            )
            await self._refresh_account_folders(account)
            self.plugin._log_mail_operation("web_create_folder", account, detail=name)
            return self._ok({"name": name})
        except Exception as exc:
            return self._error(exc)

    async def list_messages(self) -> dict[str, Any]:
        try:
            self._require_auth()
            query = self._query()
            account = self._resolve_account(
                query.get("account_id"), capability="query_enabled"
            )
            index = self._require_index()
            aid = account_key(account)
            folder = await self._folder(account, query.get("folder"))
            state = await asyncio.to_thread(index.get_state, aid, folder)
            if state is None:
                await self.plugin.sync_service.sync_account_index(account, folder=folder)
            limit = safe_int(query.get("limit"), 50, 1, 100)
            keyword = one_line(query.get("q"), 120)
            since_text = one_line(query.get("since"), 20)
            since_ts = None
            if since_text:
                try:
                    since_ts = datetime.strptime(since_text, "%Y-%m-%d").timestamp()
                except ValueError as exc:
                    raise ValueError("开始日期格式应为 YYYY-MM-DD。") from exc
            cursor = self._decode_cursor(query.get("cursor"))
            items, has_more = await asyncio.to_thread(
                index.list_headers_page,
                aid,
                folder,
                limit=limit,
                keyword=keyword,
                since_ts=since_ts,
                before_date_ts=cursor[0] if cursor else None,
                before_uid=cursor[1] if cursor else None,
                unread_only=str(query.get("unread") or "") in {"1", "true"},
            )
            next_cursor = self._encode_cursor(items[-1]) if has_more and items else ""
            stats = await asyncio.to_thread(index.stats, aid, folder)
            return self._ok(
                {
                    "items": [self._header_payload(item) for item in items],
                    "has_more": has_more,
                    "next_cursor": next_cursor,
                    "limit": limit,
                    "folder": folder,
                    "index": stats,
                    "sync_warning": one_line(
                        self.plugin._index_warnings.get(aid, ""), 180
                    ),
                }
            )
        except Exception as exc:
            return self._error(exc)

    async def get_message(self) -> dict[str, Any]:
        try:
            self._require_auth()
            query = self._query()
            account = self._resolve_account(
                query.get("account_id"), capability="query_enabled"
            )
            uid = safe_int(query.get("uid"), 0, 0, 2_147_483_647)
            if uid <= 0:
                raise ValueError("邮件 UID 必须是正整数。")
            folder = await self._folder(account, query.get("folder"))
            self.plugin._log_mail_operation("web_show", account, uid=uid)
            mail = await self._fetch_detail_shared(account, folder, uid)
            body_limit = safe_int(
                config_get(self.plugin.config, "detail_body_max_chars", 12000),
                12000,
                200,
                100000,
            )
            body = mail.body_preview(body_limit)
            index = self.plugin._mail_index
            header = (
                await asyncio.to_thread(
                    index.get_header, account_key(account), folder, uid
                )
                if index is not None
                else None
            )
            return self._ok(
                {
                    "account_id": account_key(account),
                    "folder": folder,
                    "uid": mail.uid,
                    "subject": mail.subject,
                    "from_name": mail.from_name,
                    "from_addr": mail.from_addr,
                    "reply_to": mail.reply_to,
                    "date": mail.date,
                    "date_ts": mail.timestamp,
                    "body": body,
                    "body_truncated": len(mail.body) > body_limit,
                    "body_cached": bool(
                        self.plugin._mail_index is not None
                        and self.plugin.sync_service.body_cache_enabled()
                    ),
                    "has_attachments": mail.has_attachments,
                    "message_id": mail.message_id,
                    "html": mail.html,
                    "seen": header.seen if header is not None else bool(mail.seen),
                }
            )
        except Exception as exc:
            return self._error(exc)

    async def get_cached_message(self) -> dict[str, Any]:
        try:
            self._require_auth()
            query = self._query()
            account = self._resolve_account(
                query.get("account_id"), capability="query_enabled"
            )
            folder = await self._folder(account, query.get("folder"))
            uid = safe_int(query.get("uid"), 0, 0, 2_147_483_647)
            if uid <= 0:
                raise ValueError("邮件 UID 必须是正整数。")
            index = self._require_index()
            aid = account_key(account)
            state = await asyncio.to_thread(index.get_state, aid, folder)
            if state is None:
                status = self.plugin._status.setdefault(aid, {})
                status["body_cache_misses"] = int(status.get("body_cache_misses", 0)) + 1
                raise KeyError("该文件夹尚无本地索引。")
            header = await asyncio.to_thread(index.get_header, aid, folder, uid)
            cached = await asyncio.to_thread(
                index.get_cached_body, aid, folder, state.uidvalidity, uid
            )
            if header is None or cached is None:
                status = self.plugin._status.setdefault(aid, {})
                status["body_cache_misses"] = int(status.get("body_cache_misses", 0)) + 1
                raise KeyError("这封邮件没有可用的本地正文缓存。")
            status = self.plugin._status.setdefault(aid, {})
            status["body_cache_hits"] = int(status.get("body_cache_hits", 0)) + 1
            body_limit = safe_int(
                config_get(self.plugin.config, "detail_body_max_chars", 12000),
                12000,
                200,
                100000,
            )
            body = cached.body_text[:body_limit]
            return self._ok(
                {
                    "account_id": aid,
                    "folder": folder,
                    "uid": header.uid,
                    "subject": header.subject,
                    "from_name": header.from_name,
                    "from_addr": header.from_addr,
                    "reply_to": header.reply_to,
                    "date": header.date_text,
                    "date_ts": header.date_ts,
                    "body": body,
                    "body_truncated": bool(cached.truncated)
                    or len(body) < len(cached.body_text),
                    "has_attachments": header.has_attachments,
                    "message_id": header.message_id,
                    "html": cached.html_text,
                    "seen": header.seen,
                    "from_cache": True,
                }
            )
        except Exception as exc:
            return self._error(exc)

    async def verify_message(self) -> dict[str, Any]:
        try:
            self._require_auth()
            payload = await self._json_payload()
            account = self._resolve_account(
                payload.get("account_id"), capability="query_enabled"
            )
            folder = await self._folder(account, payload.get("folder"))
            uid = safe_int(payload.get("uid"), 0, 0, 2_147_483_647)
            if uid <= 0:
                raise ValueError("邮件 UID 必须是正整数。")
            index = self._require_index()
            aid = account_key(account)
            state = await asyncio.to_thread(index.get_state, aid, folder)
            verification_key = (
                f"{self._message_key(account, folder, uid)}:"
                f"{state.uidvalidity if state is not None else 0}"
            )
            recent = self._recent_verification(verification_key)
            if recent is not None:
                return self._ok(recent)
            header = await asyncio.to_thread(index.get_header, aid, folder, uid)
            cached = (
                await asyncio.to_thread(
                    index.get_cached_body, aid, folder, state.uidvalidity, uid
                )
                if state is not None
                else None
            )
            try:
                remote = await self._fetch_detail_shared(account, folder, uid)
            except MailNotFoundError:
                return self._ok(
                    {
                        "verification_status": "deleted",
                        "message": "邮件已在云端删除或移出当前文件夹。",
                        "verification_cached": False,
                    }
                )
            changed = bool(
                header is not None
                and cached is not None
                and not self._cached_matches_remote(header, cached, remote)
            )
            result = {
                "verification_status": "changed" if changed else "current",
                "message": "云端邮件内容已变化。" if changed else "云端校验通过。",
                "verification_cached": False,
            }
            if not changed:
                self._cache_verification(verification_key, result)
            return self._ok(result)
        except Exception as exc:
            return self._error(exc)

    @staticmethod
    def _cached_matches_remote(header, cached, remote) -> bool:
        metadata_matches = (
            header.subject == remote.subject
            and header.from_name == remote.from_name
            and header.from_addr == remote.from_addr
            and header.reply_to == remote.reply_to
            and header.date_text == remote.date
            and header.has_attachments == remote.has_attachments
            and header.message_id == remote.message_id
            and header.references == remote.references
        )
        body_matches = (
            str(remote.body or "").startswith(cached.body_text)
            if cached.truncated
            else cached.body_text == str(remote.body or "")
        )
        return metadata_matches and body_matches

    async def sync_accounts(self) -> dict[str, Any]:
        try:
            self._require_auth()
            self._require_index()
            payload = await self._json_payload()
            selected_id = one_line(payload.get("account_id"), 80)
            selected_folder = payload.get("folder")
            accounts = (
                [self._resolve_account(selected_id, capability="query_enabled")]
                if selected_id
                else [
                    item
                    for item in self._enabled_accounts()
                    if item.get("query_enabled", True)
                ]
            )
            results = []
            for account in accounts:
                aid = account_key(account)
                try:
                    folder = await self._folder(account, selected_folder)
                    self.plugin._log_mail_operation("web_sync", account)
                    await self.plugin.sync_service.sync_account_index(
                        account, force_reconcile=True, folder=folder
                    )
                    stats = await asyncio.to_thread(
                        self.plugin._mail_index.stats, aid, folder
                    )
                    results.append(
                        {
                            "account_id": aid,
                            "folder": folder,
                            "success": True,
                            "index": stats,
                        }
                    )
                except Exception as exc:
                    results.append(
                        {
                            "account_id": aid,
                            "success": False,
                            "error": one_line(exc, 220),
                        }
                    )
            return self._ok({"results": results})
        except Exception as exc:
            return self._error(exc)

    async def _special_folder(self, account: dict[str, Any], kind: str) -> str:
        """按 SPECIAL-USE 标记（失败时按常见名称）找到已删除 / 垃圾邮件文件夹。"""
        index = self._require_index()
        folders = await asyncio.to_thread(index.list_folders, account_key(account))
        if not folders:
            folders = await self._refresh_account_folders(account)
        names = {
            "trash": {"trash", "deleted", "deleted items", "deleted messages", "已删除", "已删除邮件", "废件箱"},
            "junk": {"junk", "spam", "junk e-mail", "junk email", "bulk mail", "垃圾邮件", "垃圾箱"},
        }[kind]
        selectable = [item for item in folders if item.selectable]
        match = next((item for item in selectable if item.special_use == kind), None)
        if match is None:
            match = next(
                (
                    item
                    for item in selectable
                    if item.display_name.casefold() in names
                    or item.name.casefold() in names
                ),
                None,
            )
        if match is None:
            label = "已删除" if kind == "trash" else "垃圾邮件"
            raise ValueError(f"没有找到“{label}”文件夹，请先刷新文件夹清单。")
        return match.name

    async def _transfer(
        self, *, move: bool, special_target: str = ""
    ) -> dict[str, Any]:
        try:
            self._require_auth()
            payload = await self._json_payload()
            account = self._resolve_account(
                payload.get("account_id"), capability="organize_enabled"
            )
            source = await self._folder(account, payload.get("source_folder"))
            if special_target:
                target = await self._special_folder(account, special_target)
                if target == source:
                    raise ValueError(
                        "邮件已在已删除文件夹中。"
                        if special_target == "trash"
                        else "邮件已在垃圾邮件文件夹中。"
                    )
            else:
                target = await self._folder(account, payload.get("target_folder"))
            uid = safe_int(payload.get("uid"), 0, 0, 2_147_483_647)
            if uid <= 0:
                raise ValueError("邮件 UID 必须是正整数。")
            index = self._require_index()
            aid = account_key(account)
            state = await asyncio.to_thread(index.get_state, aid, source)
            if state is None:
                await self.plugin.sync_service.sync_account_index(
                    account, folder=source
                )
                state = await asyncio.to_thread(index.get_state, aid, source)
            async with self.plugin._lock_for(account):
                result = await asyncio.to_thread(
                    transfer_message,
                    account,
                    source,
                    target,
                    uid,
                    state.uidvalidity if state else None,
                    move=move,
                    timeout=self.plugin.sync_service.timeout(),
                )
                if move and state is not None:
                    await asyncio.to_thread(
                        index.mark_remote_missing, aid, source, state.uidvalidity, uid
                    )
            await self.plugin.sync_service.sync_account_index(account, folder=target)
            if move:
                await self.plugin.sync_service.sync_account_index(
                    account, folder=source, force_reconcile=True
                )
            operation = special_target or ("move" if move else "copy")
            self.plugin._log_mail_operation(
                f"web_{operation}", account, uid=uid, detail=f"{source} -> {target}"
            )
            return self._ok(asdict(result))
        except Exception as exc:
            return self._error(exc)

    async def copy_message(self) -> dict[str, Any]:
        return await self._transfer(move=False)

    async def move_message(self) -> dict[str, Any]:
        return await self._transfer(move=True)

    async def trash_message(self) -> dict[str, Any]:
        return await self._transfer(move=True, special_target="trash")

    async def spam_message(self) -> dict[str, Any]:
        return await self._transfer(move=True, special_target="junk")

    async def mark_read(self) -> dict[str, Any]:
        try:
            self._require_auth()
            payload = await self._json_payload()
            account = self._resolve_account(
                payload.get("account_id"), capability="query_enabled"
            )
            folder = await self._folder(account, payload.get("folder"))
            raw_uids = payload.get("uids")
            if not isinstance(raw_uids, list):
                raw_uids = [payload.get("uid")]
            uids = sorted(
                {safe_int(item, 0, 0, 2_147_483_647) for item in raw_uids[:500]} - {0}
            )
            if not uids:
                raise ValueError("缺少要标记的邮件 UID。")
            seen = bool(payload.get("seen", True))
            index = self._require_index()
            aid = account_key(account)
            state = await asyncio.to_thread(index.get_state, aid, folder)
            if state is None:
                raise KeyError("该文件夹尚无本地索引。")
            async with self.plugin._lock_for(account):
                await asyncio.to_thread(
                    set_seen_flags,
                    account,
                    folder,
                    uids,
                    state.uidvalidity,
                    seen,
                    self.plugin.sync_service.timeout(),
                )
                await asyncio.to_thread(
                    index.set_seen, aid, folder, state.uidvalidity, uids, seen
                )
            self.plugin._log_mail_operation(
                "web_mark_read" if seen else "web_mark_unread",
                account,
                detail=f"{folder} x{len(uids)}",
            )
            stats = await asyncio.to_thread(index.stats, aid, folder)
            return self._ok({"uids": uids, "seen": seen, "index": stats})
        except Exception as exc:
            return self._error(exc)

    def _oauth_account(self, payload: dict[str, Any]) -> dict[str, Any]:
        account = self._resolve_account(payload.get("account_id"))
        if not is_oauth(account):
            raise ValueError("该账户的登录方式不是 OAuth2，请先在插件配置中修改“登录方式”。")
        return account

    async def oauth_start(self) -> dict[str, Any]:
        try:
            self._require_auth()
            account = self._oauth_account(await self._json_payload())
            return self._ok(await asyncio.to_thread(TOKEN_STORE.start, account))
        except Exception as exc:
            return self._error(exc)

    async def oauth_complete(self) -> dict[str, Any]:
        try:
            self._require_auth()
            payload = await self._json_payload()
            account = self._oauth_account(payload)
            await asyncio.to_thread(
                TOKEN_STORE.complete,
                account,
                str(payload.get("redirect_url") or "")[:8192],
                self.plugin.sync_service.timeout(),
            )
            self.plugin._log_mail_operation("web_oauth_authorized", account)
            self.plugin.notification_service.restart_idle()
            return self._ok(TOKEN_STORE.status(account))
        except Exception as exc:
            return self._error(exc)

    async def oauth_revoke(self) -> dict[str, Any]:
        try:
            self._require_auth()
            account = self._oauth_account(await self._json_payload())
            await asyncio.to_thread(TOKEN_STORE.revoke, account)
            self.plugin._log_mail_operation("web_oauth_revoked", account)
            return self._ok(TOKEN_STORE.status(account))
        except Exception as exc:
            return self._error(exc)

    @staticmethod
    def _addresses(value: Any) -> tuple[str, ...]:
        if value is None:
            return ()
        values = value if isinstance(value, list) else re.split(r"[,;\n]", str(value))
        return tuple(one_line(item, 320) for item in values if one_line(item, 320))

    def _draft_payload(self, draft: MailDraft) -> dict[str, Any]:
        payload = asdict(draft)
        payload["attachments"] = []
        for attachment_id in getattr(draft, "attachment_ids", ()):
            try:
                record = self.plugin._attachment_store().get(
                    attachment_id, draft.account_id
                )
                payload["attachments"].append(record.payload())
            except (ValueError, KeyError, OSError, RuntimeError):
                payload["attachments"].append(
                    {
                        "attachment_id": attachment_id,
                        "filename": "附件不可用",
                        "missing": True,
                    }
                )
        return payload

    @staticmethod
    def _attachment_ids(value: Any) -> tuple[str, ...]:
        if not isinstance(value, list) or any(
            not isinstance(item, str) or not item or len(item) > 128 for item in value
        ):
            raise ValueError("附件列表必须是有效的附件 ID 数组。")
        if len(value) != len(set(value)):
            raise ValueError("同一附件不能重复添加。")
        return tuple(value)

    def _write_draft(
        self, account_id: str, attachment_ids, operation, *args, **kwargs
    ):
        if attachment_ids is None:
            return operation(*args, **kwargs)
        with self.plugin._attachment_store().lease(attachment_ids, account_id):
            return operation(*args, attachment_ids=attachment_ids, **kwargs)

    def _validate_draft(self, account, draft):
        with self.plugin._attachment_store().lease(
            getattr(draft, "attachment_ids", ()), draft.account_id
        ):
            build_draft_message(
                account,
                draft.to_addrs,
                draft.cc_addrs,
                draft.bcc_addrs,
                draft.subject,
                draft.body_text,
            )

    @staticmethod
    def _draft_summary_payload(draft: MailDraft) -> dict[str, Any]:
        return {
            "draft_id": draft.draft_id,
            "account_id": draft.account_id,
            "to_addrs": draft.to_addrs,
            "subject": draft.subject,
            "source": draft.source,
            "status": draft.status,
            "revision": draft.revision,
            "updated_at": draft.updated_at,
            "sent_at": draft.sent_at,
            "last_error": draft.last_error,
            "reply_uid": draft.reply_uid,
            "attachment_count": len(getattr(draft, "attachment_ids", ())),
        }

    async def list_drafts(self) -> dict[str, Any]:
        try:
            self._require_auth()
            index = self._require_index()
            query = self._query()
            aid = one_line(query.get("account_id"), 80)
            status = one_line(query.get("status"), 32)
            if aid:
                self._resolve_account(aid)
            if status and status not in _DRAFT_STATUSES:
                raise ValueError("草稿状态无效。")
            drafts = await asyncio.to_thread(
                index.list_drafts,
                aid or None,
                status or None,
                safe_int(query.get("limit"), 100, 1, 300),
            )
            return self._ok(
                {"items": [self._draft_summary_payload(item) for item in drafts]}
            )
        except Exception as exc:
            return self._error(exc)

    async def get_draft(self) -> dict[str, Any]:
        try:
            self._require_auth()
            index = self._require_index()
            draft_id = one_line(self._query().get("draft_id"), 64)
            if not draft_id:
                raise ValueError("缺少草稿 ID。")
            draft = await asyncio.to_thread(index.get_draft, draft_id)
            if draft is None:
                raise KeyError("草稿不存在。")
            self._resolve_account(draft.account_id)
            return self._ok(await asyncio.to_thread(self._draft_payload, draft))
        except Exception as exc:
            return self._error(exc)

    async def create_draft(self) -> dict[str, Any]:
        try:
            self._require_auth()
            index = self._require_index()
            payload = await self._json_payload()
            account = self._resolve_account(payload.get("account_id"))
            reply_uid = None
            if payload.get("reply_uid") not in (None, ""):
                try:
                    reply_uid = int(payload.get("reply_uid"))
                except (TypeError, ValueError) as exc:
                    raise ValueError("回复邮件 UID 必须是正整数。") from exc
                if reply_uid <= 0:
                    raise ValueError("回复邮件 UID 必须是正整数。")
            aid = account_key(account)
            draft = await asyncio.to_thread(
                self._write_draft,
                aid,
                self._attachment_ids(payload.get("attachment_ids", [])),
                index.create_draft,
                aid,
                to_addrs=self._addresses(payload.get("to_addrs")),
                cc_addrs=self._addresses(payload.get("cc_addrs")),
                bcc_addrs=self._addresses(payload.get("bcc_addrs")),
                subject=str(payload.get("subject") or "")[:998],
                body_text=str(payload.get("body_text") or "")[:500_000],
                reply_folder=one_line(payload.get("reply_folder"), 180),
                reply_uid=reply_uid,
                source="user",
                status="editing",
            )
            return self._ok(await asyncio.to_thread(self._draft_payload, draft))
        except Exception as exc:
            return self._error(exc)

    async def update_draft(self) -> dict[str, Any]:
        try:
            self._require_auth()
            index = self._require_index()
            payload = await self._json_payload()
            draft_id = one_line(payload.get("draft_id"), 64)
            if not draft_id:
                raise ValueError("缺少草稿 ID。")
            lock = self._draft_send_locks.setdefault(draft_id, asyncio.Lock())
            async with lock:
                current = await asyncio.to_thread(index.get_draft, draft_id)
                if current is None:
                    raise KeyError("草稿不存在。")
                self._resolve_account(current.account_id)
                if current.status in {"sending", "sent", "cancelled"}:
                    raise PermissionError("发送中、已发送或已取消的草稿不能继续编辑。")
                changes: dict[str, Any] = {}
                for key in ("to_addrs", "cc_addrs", "bcc_addrs"):
                    if key in payload:
                        changes[key] = self._addresses(payload.get(key))
                if "subject" in payload:
                    changes["subject"] = str(payload.get("subject") or "")[:998]
                if "body_text" in payload:
                    changes["body_text"] = str(payload.get("body_text") or "")[:500_000]
                changes["status"] = "editing"
                changes["last_error"] = ""
                updated = await asyncio.to_thread(
                    self._write_draft,
                    current.account_id,
                    self._attachment_ids(payload["attachment_ids"])
                    if "attachment_ids" in payload
                    else None,
                    index.update_draft,
                    draft_id,
                    safe_int(payload.get("revision"), 0, 0, 2_147_483_647),
                    **changes,
                )
            return self._ok(await asyncio.to_thread(self._draft_payload, updated))
        except Exception as exc:
            return self._error(exc)

    async def approve_draft(self) -> dict[str, Any]:
        try:
            self._require_auth()
            index = self._require_index()
            payload = await self._json_payload()
            draft_id = one_line(payload.get("draft_id"), 64)
            if not draft_id:
                raise ValueError("缺少草稿 ID。")
            lock = self._draft_send_locks.setdefault(draft_id, asyncio.Lock())
            async with lock:
                draft = await asyncio.to_thread(index.get_draft, draft_id)
                if draft is None:
                    raise KeyError("草稿不存在。")
                if draft.status in {"sending", "sent", "cancelled"}:
                    raise PermissionError("发送中、已发送或已取消的草稿不能重新审核。")
                account = self._resolve_account(
                    draft.account_id, capability="send_enabled"
                )
                await asyncio.to_thread(self._validate_draft, account, draft)
                approved = await asyncio.to_thread(
                    index.update_draft,
                    draft_id,
                    safe_int(payload.get("revision"), 0, 0, 2_147_483_647),
                    status="approved",
                    last_error="",
                )
            return self._ok(await asyncio.to_thread(self._draft_payload, approved))
        except Exception as exc:
            return self._error(exc)

    async def delete_draft(self) -> dict[str, Any]:
        try:
            self._require_auth()
            index = self._require_index()
            payload = await self._json_payload()
            draft_id = one_line(payload.get("draft_id"), 64)
            if not draft_id:
                raise ValueError("缺少草稿 ID。")
            lock = self._draft_send_locks.setdefault(draft_id, asyncio.Lock())
            async with lock:
                draft = await asyncio.to_thread(index.get_draft, draft_id)
                if draft is None:
                    raise KeyError("草稿不存在。")
                self._resolve_account(draft.account_id)
                if draft.status == "sending":
                    raise PermissionError("发送中的草稿不能删除。")
                deleted = await asyncio.to_thread(
                    index.delete_draft,
                    draft_id,
                    safe_int(payload.get("revision"), 0, 0, 2_147_483_647),
                )
                if not deleted:
                    raise RuntimeError("草稿已被其他操作修改，请刷新后重试。")
            return self._ok({"draft_id": draft_id, "deleted": True})
        except Exception as exc:
            return self._error(exc)

    async def send_draft(self) -> dict[str, Any]:
        try:
            self._require_auth()
            payload = await self._json_payload()
            draft_id = one_line(payload.get("draft_id"), 64)
            expected_revision = safe_int(payload.get("revision"), 0, 0, 2_147_483_647)
            if not draft_id:
                return self._error("缺少草稿 ID。")
            sent = await self.plugin.draft_service.send_approved_draft(
                draft_id,
                expected_revision,
                lambda aid: self._resolve_account(aid, capability="send_enabled"),
            )
            return self._ok(await asyncio.to_thread(self._draft_payload, sent))
        except Exception as exc:
            logger.warning(
                "%s 草稿发送失败 error=%s", LOG_PREFIX, one_line(exc, 220)
            )
            return self._error(f"发送失败：{one_line(exc, 240)}")

    async def quick_send_draft(self) -> dict[str, Any]:
        """人工在 WebUI 编写的草稿可直接校验、批准并发送；Bot 草稿仍需先人工审核。"""
        try:
            self._require_auth()
            index = self._require_index()
            payload = await self._json_payload()
            draft_id = one_line(payload.get("draft_id"), 64)
            expected_revision = safe_int(payload.get("revision"), 0, 0, 2_147_483_647)
            if not draft_id:
                return self._error("缺少草稿 ID。")
            lock = self._draft_send_locks.setdefault(draft_id, asyncio.Lock())
            async with lock:
                draft = await asyncio.to_thread(index.get_draft, draft_id)
                if draft is None:
                    raise KeyError("草稿不存在。")
                if draft.source != "user":
                    raise PermissionError("Bot 创建的草稿必须先点击“审核通过”后再发送。")
                if draft.status in {"sending", "sent", "cancelled"}:
                    raise PermissionError("当前草稿状态不能发送。")
                account = self._resolve_account(
                    draft.account_id, capability="send_enabled"
                )
                if draft.status != "approved":
                    await asyncio.to_thread(self._validate_draft, account, draft)
                    draft = await asyncio.to_thread(
                        index.update_draft,
                        draft_id,
                        expected_revision,
                        status="approved",
                        last_error="",
                    )
                    expected_revision = draft.revision
            sent = await self.plugin.draft_service.send_approved_draft(
                draft_id,
                expected_revision,
                lambda aid: self._resolve_account(aid, capability="send_enabled"),
                operation="web_quick_send",
            )
            return self._ok(await asyncio.to_thread(self._draft_payload, sent))
        except Exception as exc:
            logger.warning(
                "%s 快捷发送草稿失败 error=%s", LOG_PREFIX, one_line(exc, 220)
            )
            return self._error(f"发送失败：{one_line(exc, 240)}")
