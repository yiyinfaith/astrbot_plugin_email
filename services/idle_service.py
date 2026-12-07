"""IMAP 长连接监听：每个账户保持一条已登录的连接，邮箱有变化时立即唤醒后台检查。

- 服务器支持 IDLE 时等待服务器推送（几乎即时）；
- 不支持时（例如 163）在同一连接上按检查间隔执行 STATUS，比较邮件数 / UIDNEXT / 未读数。

两种方式都不必每隔一分钟重新登录邮箱（频繁登录容易触发“异地登录”提醒），
监听正常时后台只在有变化时和每 15 分钟兜底时登录检查。线程内全部是阻塞 IO，
与事件循环之间只通过 call_soon_threadsafe 传递“某账户有变化”的信号。
"""

from __future__ import annotations

import asyncio
import random
import threading
import time
from typing import Any, Callable

from astrbot.api import logger

from ..core.accounts import account_folder, account_key
from ..core.config import one_line
from ..core.constants import (
    IDLE_CYCLE_SECONDS,
    IDLE_RECONNECT_MAX_SECONDS,
    IDLE_RECONNECT_MIN_SECONDS,
    LOG_PREFIX,
)
from ..mail.imap_client import ImapMailbox, folder_status, idle_once, supports_idle

HEALTHY_STATES = {"active", "watching"}


class ImapIdleWatcher:
    def __init__(
        self,
        timeout: int,
        on_change: Callable[[str], None],
        status_interval: Callable[[], int] = lambda: 60,
    ) -> None:
        self.timeout = timeout
        self.on_change = on_change
        self.status_interval = status_interval
        self._stop = threading.Event()
        self._threads: dict[str, threading.Thread] = {}
        self._state: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def state(self, aid: str) -> dict[str, Any]:
        with self._lock:
            return dict(self._state.get(aid) or {"state": "off"})

    def healthy(self, aid: str) -> bool:
        return self.state(aid).get("state") in HEALTHY_STATES

    def _set_state(self, aid: str, **values: Any) -> None:
        with self._lock:
            self._state.setdefault(aid, {}).update(values)

    def start(self, accounts: list[dict[str, Any]]) -> None:
        self._stop.clear()
        for account in accounts:
            aid = account_key(account)
            if aid in self._threads:
                continue
            thread = threading.Thread(
                target=self._run,
                args=(dict(account),),
                name=f"email-idle-{aid}",
                daemon=True,
            )
            self._threads[aid] = thread
            self._set_state(aid, state="connecting", detail="", since=time.time())
            thread.start()

    def stop(self) -> None:
        self._stop.set()
        threads = list(self._threads.values())
        self._threads.clear()
        for thread in threads:
            thread.join(timeout=5)

    def _run(self, account: dict[str, Any]) -> None:
        aid = account_key(account)
        delay = IDLE_RECONNECT_MIN_SECONDS
        while not self._stop.is_set():
            connected_at = 0.0
            try:
                with ImapMailbox(
                    account, self.timeout, folder=account_folder(account)
                ) as mailbox:
                    connected_at = time.monotonic()
                    if supports_idle(mailbox.conn):
                        self._watch_idle(aid, mailbox)
                    else:
                        self._watch_status(aid, mailbox, account_folder(account))
            except Exception as exc:
                if self._stop.is_set():
                    break
                # 连接维持了较长时间才断开，说明是正常的服务端超时，快速重连
                if connected_at and time.monotonic() - connected_at > 600:
                    delay = IDLE_RECONNECT_MIN_SECONDS
                self._set_state(
                    aid,
                    state="reconnecting",
                    detail=f"{type(exc).__name__}: {one_line(exc, 120)}",
                    since=time.time(),
                )
                logger.warning(
                    "%s IMAP 长连接中断，%s 秒后重连 account=%s error_type=%s",
                    LOG_PREFIX,
                    int(delay),
                    aid,
                    type(exc).__name__,
                )
                # 断线期间也让后台检查一次，避免漏信
                self.on_change(aid)
                self._stop.wait(delay * random.uniform(0.8, 1.2))
                delay = min(IDLE_RECONNECT_MAX_SECONDS, delay * 2)
        self._set_state(aid, state="off", detail="", since=time.time())

    def _changed(self, aid: str) -> None:
        self._set_state(aid, last_event_at=time.time())
        self.on_change(aid)

    def _watch_idle(self, aid: str, mailbox: ImapMailbox) -> None:
        self._set_state(aid, state="active", mode="idle", detail="", since=time.time())
        while not self._stop.is_set():
            if idle_once(mailbox, IDLE_CYCLE_SECONDS, self._stop.is_set):
                self._changed(aid)

    def _watch_status(self, aid: str, mailbox: ImapMailbox, folder: str) -> None:
        """服务器不支持 IDLE：保持登录，在同一连接上定期 STATUS。"""
        # 关闭已选中的文件夹，STATUS 不应作用于当前选中的文件夹
        try:
            mailbox.conn.close()
        except Exception:
            pass
        previous = folder_status(mailbox, folder)
        self._set_state(aid, state="watching", mode="status", detail="", since=time.time())
        while not self._stop.wait(max(30, int(self.status_interval()))):
            current = folder_status(mailbox, folder)
            if current != previous:
                previous = current
                self._changed(aid)


def make_change_callback(
    loop: asyncio.AbstractEventLoop, triggered: set[str], wake: asyncio.Event
) -> Callable[[str], None]:
    def _mark(aid: str) -> None:
        triggered.add(aid)
        wake.set()

    def callback(aid: str) -> None:
        try:
            loop.call_soon_threadsafe(_mark, aid)
        except RuntimeError:
            # 事件循环已关闭（插件正在卸载）
            pass

    return callback
