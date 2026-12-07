from __future__ import annotations

import asyncio
import hashlib
import json
import time
from datetime import datetime, timedelta
from typing import Any

from astrbot.api import logger

from ..core.accounts import account_folder, account_key
from ..core.config import config_get, one_line, resolve_cache_retention_days, safe_int
from ..core.constants import LOG_PREFIX
from ..mail.imap_client import (
    MailboxChangedError,
    MailNotFoundError,
    fetch_detail,
    fetch_detail_checked,
    fetch_latest,
    query_since,
    sync_headers,
)
from ..mail.imap_client import (
    download_attachment as download_imap_attachment,
)
from ..mail.imap_client import (
    list_attachments as list_imap_attachments,
)
from ..mail.imap_client import (
    list_folders as list_imap_folders,
)
from ..mail.parser import ParsedMail


class MailSyncService:
    """负责本地邮件头索引同步、文件夹清单、正文缓存与远端详情/附件拉取。"""

    def __init__(self, plugin: Any) -> None:
        self.plugin = plugin

    def timeout(self) -> int:
        return safe_int(
            config_get(self.plugin.config, "network_timeout_seconds", 20), 20, 5, 120
        )

    def query_limit(self) -> int:
        return safe_int(
            config_get(self.plugin.config, "max_query_results", 20), 20, 1, 50
        )

    def initial_index_days(self) -> int:
        return safe_int(
            config_get(self.plugin.config, "local_index_initial_days", 90), 90, 1, 3650
        )

    def initial_index_limit(self) -> int:
        return safe_int(
            config_get(self.plugin.config, "local_index_initial_max_messages", 500),
            500,
            20,
            10000,
        )

    def index_batch_limit(self) -> int:
        return safe_int(
            config_get(self.plugin.config, "local_index_sync_batch_size", 100),
            100,
            10,
            1000,
        )

    def reconcile_interval_seconds(self) -> int:
        hours = safe_int(
            config_get(self.plugin.config, "local_index_reconcile_interval_hours", 24),
            24,
            1,
            720,
        )
        return hours * 3600

    def folder_catalog_refresh_seconds(self) -> int:
        hours = safe_int(
            config_get(self.plugin.config, "folder_list_refresh_interval_hours", 6),
            6,
            1,
            720,
        )
        return hours * 3600

    def secondary_folders_per_poll(self) -> int:
        try:
            value = int(config_get(self.plugin.config, "secondary_folders_per_poll", 1))
        except (TypeError, ValueError):
            value = 1
        return max(0, min(10, value))

    def body_cache_enabled(self) -> bool:
        return (
            str(config_get(self.plugin.config, "body_cache_mode") or "on_demand").lower()
            == "on_demand"
        )

    def body_cache_retention_days(self) -> int:
        return resolve_cache_retention_days(
            self.plugin.config, legacy_key="body_cache_retention_days", default=90
        )

    def body_cache_max_total_bytes(self) -> int:
        megabytes = safe_int(
            config_get(self.plugin.config, "body_cache_max_total_mb", 200),
            200,
            10,
            10240,
        )
        return megabytes * 1024 * 1024

    def purge_cached_body_on_remote_delete(self) -> bool:
        return bool(
            config_get(self.plugin.config, "body_cache_purge_on_remote_delete", True)
        )

    async def cache_mail_body(
        self,
        account: dict[str, Any],
        uidvalidity: int,
        mail: ParsedMail,
        folder: str | None = None,
    ) -> None:
        index = self.plugin._mail_index
        if index is None or not self.body_cache_enabled():
            return
        await asyncio.to_thread(
            index.cache_body,
            account_key(account),
            str(folder or account_folder(account)),
            int(uidvalidity),
            int(mail.uid),
            str(mail.body or ""),
            self.body_cache_max_total_bytes(),
        )
        await asyncio.to_thread(
            index.prune_body_cache,
            self.body_cache_retention_days(),
            self.body_cache_max_total_bytes(),
        )

    async def sync_index_locked(
        self,
        account: dict[str, Any],
        *,
        force_reconcile: bool = False,
        backfill_since: datetime | None = None,
        folder: str | None = None,
    ) -> Any | None:
        index = self.plugin._mail_index
        if index is None:
            return None
        aid = account_key(account)
        target_folder = str(folder or account_folder(account))
        state = await asyncio.to_thread(index.get_state, aid, target_folder)
        now = datetime.now().timestamp()
        reconcile = force_reconcile or bool(
            state and now - state.last_reconcile_at >= self.reconcile_interval_seconds()
        )
        initial_since = backfill_since or (
            datetime.now() - timedelta(days=self.initial_index_days())
        )
        sync_args = (
            account,
            state.uidvalidity if state else None,
            state.last_synced_uid if state else 0,
            initial_since,
            self.initial_index_limit()
            if backfill_since is None
            else max(self.query_limit(), 50),
            self.index_batch_limit(),
            self.timeout(),
            reconcile,
            backfill_since is not None,
            state.history_before_uid if state else 0,
            state.history_complete if state else False,
        )
        started = time.monotonic()
        try:
            if target_folder == account_folder(account):
                result = await asyncio.to_thread(sync_headers, *sync_args)
            else:
                result = await asyncio.to_thread(
                    sync_headers, *sync_args, folder=target_folder
                )
        finally:
            self.plugin._status.setdefault(aid, {})["last_imap_duration_ms"] = round(
                (time.monotonic() - started) * 1000
            )
        apply_result = await asyncio.to_thread(
            index.apply_sync,
            aid,
            target_folder,
            result.uidvalidity,
            result.scanned_through_uid,
            result.headers,
            result.remote_uids,
            result.history_before_uid,
            result.history_complete,
        )
        if result.remote_uids is not None and self.purge_cached_body_on_remote_delete():
            await asyncio.to_thread(
                index.purge_remote_missing_bodies, aid, target_folder
            )
        if result.remote_uids is not None and self.body_cache_enabled():
            await asyncio.to_thread(
                index.prune_body_cache,
                self.body_cache_retention_days(),
                self.body_cache_max_total_bytes(),
            )
        changed = apply_result.uidvalidity_changed
        if (changed or result.uidvalidity_changed) and target_folder == account_folder(
            account
        ):
            baseline = max(0, int(result.uidnext) - 1)
            await self.plugin.put_kv_data(self.plugin._cursor_key(account), baseline)
            logger.warning(
                "%s 邮箱 UIDVALIDITY 已变化，旧索引已失效 account=%s folder=%s baseline=%s",
                LOG_PREFIX,
                aid,
                one_line(target_folder, 100),
                baseline,
            )
        if (
            apply_result.header_changes
            or apply_result.remote_state_changes
            or apply_result.history_state_changed
        ):
            logger.info(
                "%s 邮件头索引已更新 account=%s folder=%s headers=%s remote_changes=%s history_changed=%s reconcile=%s history_complete=%s",
                LOG_PREFIX,
                aid,
                one_line(target_folder, 100),
                apply_result.header_changes,
                apply_result.remote_state_changes,
                apply_result.history_state_changed,
                bool(result.remote_uids is not None),
                bool(result.history_complete),
            )
        elif not (changed or result.uidvalidity_changed):
            logger.debug(
                "%s 邮件头索引同步无变化 account=%s folder=%s reconcile=%s",
                LOG_PREFIX,
                aid,
                one_line(target_folder, 100),
                bool(result.remote_uids is not None),
            )
        self.plugin._index_warnings.pop(aid, None)
        return result

    async def sync_account_index(
        self,
        account: dict[str, Any],
        *,
        force_reconcile: bool = False,
        backfill_since: datetime | None = None,
        folder: str | None = None,
    ) -> Any | None:
        async with self.plugin._lock_for(account):
            return await self.sync_index_locked(
                account,
                force_reconcile=force_reconcile,
                backfill_since=backfill_since,
                folder=folder,
            )

    async def refresh_folder_catalog(
        self, account: dict[str, Any], *, force: bool = False
    ):
        index = self.plugin._mail_index
        if index is None:
            return []
        aid = account_key(account)
        cached = await asyncio.to_thread(index.list_folders, aid)
        newest_seen = max((item.last_seen_at for item in cached), default=0.0)
        if (
            not force
            and cached
            and datetime.now().timestamp() - newest_seen
            < self.folder_catalog_refresh_seconds()
        ):
            return cached
        try:
            folders = await asyncio.to_thread(
                list_imap_folders, account, self.timeout()
            )
        except Exception as exc:
            logger.warning(
                "%s IMAP 文件夹清单刷新失败 account=%s host=%s port=%s security=%s proxy=%s error_type=%s error=%s",
                LOG_PREFIX,
                aid,
                one_line(account.get("imap_host"), 160) or "(empty)",
                account.get("imap_port", ""),
                one_line(account.get("imap_security"), 20) or "(empty)",
                one_line(account.get("proxy_type"), 20) or "none",
                type(exc).__name__,
                one_line(exc, 500),
            )
            raise
        await asyncio.to_thread(index.replace_folders, aid, folders)
        logger.info(
            "%s IMAP 文件夹清单已刷新 account=%s folders=%s",
            LOG_PREFIX,
            aid,
            len(folders),
        )
        return await asyncio.to_thread(index.list_folders, aid)

    async def sync_secondary_folder_step(self, account: dict[str, Any]) -> None:
        if (
            self.plugin._mail_index is None
            or not config_get(self.plugin.config, "local_index_all_folders", True)
            or not account.get("query_enabled", True)
        ):
            return
        batch = self.secondary_folders_per_poll()
        if batch <= 0:
            return
        try:
            folders = await self.refresh_folder_catalog(account)
            aid = account_key(account)
            candidates = []
            for folder in folders:
                if not folder.selectable or folder.name == account_folder(account):
                    continue
                state = await asyncio.to_thread(
                    self.plugin._mail_index.get_state, aid, folder.name
                )
                candidates.append((folder, state))
            candidates.sort(
                key=lambda item: (
                    item[1] is not None,
                    bool(item[1] and item[1].history_complete),
                    item[1].last_sync_at if item[1] else 0.0,
                    item[0].name.casefold(),
                )
            )
            for folder, _state in candidates[:batch]:
                await self.sync_account_index(account, folder=folder.name)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "%s 次要文件夹渐进索引失败 account=%s error=%s",
                LOG_PREFIX,
                account_key(account),
                one_line(exc, 220),
            )
            raise

    async def query_mail_headers(
        self, account: dict[str, Any], since: datetime, limit: int
    ) -> list[ParsedMail]:
        index = self.plugin._mail_index
        if index is None:
            return await asyncio.to_thread(
                query_since, account, since, limit, self.timeout()
            )
        sync_error: Exception | None = None
        aid = account_key(account)
        try:
            await self.sync_account_index(account)
            default_boundary = datetime.now() - timedelta(
                days=self.initial_index_days()
            )
            state = await asyncio.to_thread(
                index.get_state, aid, account_folder(account)
            )
            if since < default_boundary and not (state and state.history_complete):
                await self.sync_account_index(account, backfill_since=since)
            self.plugin._index_warnings.pop(aid, None)
        except Exception as exc:
            sync_error = exc
            self.plugin._index_warnings[aid] = one_line(exc, 180)
            logger.warning(
                "%s 邮件头索引同步失败，尝试使用本地缓存 account=%s error=%s",
                LOG_PREFIX,
                aid,
                one_line(exc, 180),
            )
        mails = await asyncio.to_thread(
            index.query_since, aid, account_folder(account), since, limit
        )
        if mails or sync_error is None:
            return mails
        raise RuntimeError(f"云端同步失败且本地没有可用索引：{one_line(sync_error)}")

    async def fetch_remote_detail(
        self, account: dict[str, Any], uid: int, folder: str | None = None
    ) -> ParsedMail:
        effective_folder = str(folder or account_folder(account))
        index = self.plugin._mail_index
        if index is None:
            if effective_folder != account_folder(account):
                account = dict(account, folder=effective_folder)
            return await asyncio.to_thread(
                fetch_detail, account, int(uid), self.timeout()
            )
        aid = account_key(account)
        async with self.plugin._lock_for(account):
            state = await asyncio.to_thread(index.get_state, aid, effective_folder)
            if state is None:
                await self.sync_index_locked(account, folder=effective_folder)
                state = await asyncio.to_thread(index.get_state, aid, effective_folder)
            expected_uidvalidity = state.uidvalidity if state else None
            try:
                detail_args = (
                    account,
                    int(uid),
                    expected_uidvalidity,
                    self.timeout(),
                )
                if effective_folder == account_folder(account):
                    uidvalidity, mail = await asyncio.to_thread(
                        fetch_detail_checked, *detail_args
                    )
                else:
                    uidvalidity, mail = await asyncio.to_thread(
                        fetch_detail_checked, *detail_args, folder=effective_folder
                    )
            except MailNotFoundError as exc:
                if expected_uidvalidity is not None:
                    await asyncio.to_thread(
                        index.mark_remote_missing,
                        aid,
                        effective_folder,
                        expected_uidvalidity,
                        int(uid),
                    )
                    if self.purge_cached_body_on_remote_delete():
                        await asyncio.to_thread(
                            index.purge_remote_missing_bodies, aid, effective_folder
                        )
                raise MailNotFoundError(
                    f"UID {uid} 已在云端删除、移动，或不再属于当前文件夹；本地索引已标记失效。"
                ) from exc
            except MailboxChangedError as exc:
                await self.sync_index_locked(
                    account, force_reconcile=True, folder=effective_folder
                )
                raise MailboxChangedError(
                    exc.expected_uidvalidity, exc.actual_uidvalidity
                ) from exc
            await asyncio.to_thread(
                index.upsert_header, aid, effective_folder, uidvalidity, mail
            )
            await self.cache_mail_body(account, uidvalidity, mail, effective_folder)
            return mail

    async def fetch_latest_detail(
        self, account: dict[str, Any], since: datetime | None
    ) -> ParsedMail | None:
        index = self.plugin._mail_index
        if index is None:
            return await asyncio.to_thread(
                fetch_latest, account, since, self.timeout()
            )
        await self.sync_account_index(account)
        if since is not None:
            default_boundary = datetime.now() - timedelta(
                days=self.initial_index_days()
            )
            if since < default_boundary:
                await self.sync_account_index(account, backfill_since=since)
        for _ in range(5):
            header = await asyncio.to_thread(
                index.latest, account_key(account), account_folder(account), since
            )
            if header is None:
                return None
            try:
                return await self.fetch_remote_detail(account, header.uid)
            except MailNotFoundError:
                continue
        raise MailNotFoundError("连续多封本地索引邮件已在云端失效，请稍后重新同步。")

    async def _attachment_manifest(
        self, account: dict[str, Any], uid: int, folder: str
    ):
        if int(uid) <= 0:
            raise ValueError("uid 必须是正整数。")
        index = self.plugin._mail_index
        state = None
        if index is not None:
            state = await asyncio.to_thread(
                index.get_state, account_key(account), folder
            )
            if state is None:
                await self.sync_index_locked(account, folder=folder)
                state = await asyncio.to_thread(
                    index.get_state, account_key(account), folder
                )
        return await asyncio.to_thread(
            list_imap_attachments,
            account,
            int(uid),
            state.uidvalidity if state else None,
            self.timeout(),
            folder=folder,
        )

    async def list_mail_attachments(
        self, account: dict[str, Any], uid: int, folder: str | None = None
    ) -> list[dict[str, Any]]:
        effective_folder = folder or account_folder(account)
        async with self.plugin._lock_for(account):
            generation, items = await self._attachment_manifest(
                account, uid, effective_folder
            )
        return [dict(item, uidvalidity=generation) for item in items]

    async def download_mail_attachment(
        self,
        account: dict[str, Any],
        uid: int,
        part_id: str,
        folder: str | None = None,
    ):
        store = self.plugin._attachment_store()
        effective_folder = folder or account_folder(account)
        aid = account_key(account)
        async with self.plugin._attachment_download_lock, self.plugin._lock_for(account):
            generation, items = await self._attachment_manifest(
                account, uid, effective_folder
            )
            item = next(
                (entry for entry in items if entry["part_id"] == str(part_id)), None
            )
            if item is None:
                raise ValueError("附件不存在，请重新获取附件列表。")
            source_key = hashlib.sha256(
                json.dumps(
                    [effective_folder, generation, int(uid), item], sort_keys=True
                ).encode()
            ).hexdigest()
            cached = await asyncio.to_thread(store.find_source, aid, source_key)
            if cached is not None:
                return cached

            def write_attachment(path, max_bytes):
                download_imap_attachment(
                    account,
                    int(uid),
                    str(part_id),
                    path,
                    generation,
                    self.timeout(),
                    folder=effective_folder,
                    max_bytes=max_bytes,
                )

            return await asyncio.to_thread(
                store.receive_file,
                aid,
                write_attachment,
                filename=item["filename"],
                content_type=item["content_type"],
                expected_size=int(item.get("size_bytes") or 0),
                source_key=source_key,
            )
