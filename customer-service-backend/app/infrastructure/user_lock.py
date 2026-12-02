"""按用户维度的锁，统一入口。

为什么需要：
DialogueService 的一次请求是 load_state -> LLM -> save_state，
其中 LLM 可能耗时数秒。两个并发请求会读到同一份旧 state，
各自写回后后写覆盖先写，造成轮次丢失和槽位错乱。
把整个 read-modify-write 包进同一把锁，第二个请求就会等待，
等它真正开始 load 时，看到的是第一个请求刚写回的新 state。

两种实现（由 DISTRIBUTED_LOCK_ENABLED 切换，业务层无需改动）：
- 进程内 asyncio.Lock：单实例够用，开销最低；
- Redis 分布式锁：多实例部署必选，跨进程互斥。

降级策略：Redis 连不上时自动回落到进程内锁并打 WARNING，保证对话不中断。
注意降级后只保证单实例内互斥，多实例下会有风险，日志可观测。
"""

from __future__ import annotations

import asyncio
import os
from collections import OrderedDict
from typing import Final

from loguru import logger

from app.infrastructure.distributed_lock import DistributedLock

# 进程内锁表：最多保留多少把，防止字典无限增长
MAX_LOCKS: Final[int] = 4096
_locks: OrderedDict[str, asyncio.Lock] = OrderedDict()
_guard: asyncio.Lock = asyncio.Lock()


def is_distributed_lock_enabled() -> bool:
    """是否启用 Redis 分布式锁；默认开启。"""
    return os.getenv("DISTRIBUTED_LOCK_ENABLED", "true").strip().lower() in ("1", "true", "yes")


async def get_user_lock(user_id: str) -> asyncio.Lock | UserLock:
    """取该用户专属的锁，返回支持 async with 的对象。

    DialogueService 里的用法是 `async with await get_user_lock(sender_id)`，
    两种锁都支持该协议，所以这里切换实现不需要改任何业务代码。
    """
    if is_distributed_lock_enabled():
        return UserLock(user_id)
    return await _get_local_lock(user_id)


async def _get_local_lock(user_id: str) -> asyncio.Lock:
    """取进程内锁；不存在则创建，最近使用过的移到队尾。"""
    async with _guard:
        lock = _locks.get(user_id)

        if lock is None:
            lock = asyncio.Lock()
            _locks[user_id] = lock
        else:
            _locks.move_to_end(user_id)

        # 超限时淘汰最旧且当前没人持有的锁，防止内存泄漏
        while len(_locks) > MAX_LOCKS:
            oldest_user, oldest_lock = next(iter(_locks.items()))
            if oldest_lock.locked():
                break
            del _locks[oldest_user]

        return lock


class UserLock:
    """优先用 Redis 分布式锁，连接失败时降级到进程内锁。"""

    def __init__(self, user_id: str):
        self.user_id = user_id
        self._dist_lock: DistributedLock | None = None
        self._local_lock: asyncio.Lock | None = None
        self._using_local = False

    async def __aenter__(self) -> "UserLock":
        if is_distributed_lock_enabled():
            self._dist_lock = DistributedLock(
                key=f"dialogue:lock:{self.user_id}",
                ttl=int(os.getenv("DISTRIBUTED_LOCK_TTL", "30")),
                renew_interval=int(os.getenv("DISTRIBUTED_LOCK_RENEW_INTERVAL", "10")),
                acquire_timeout=float(os.getenv("DISTRIBUTED_LOCK_ACQUIRE_TIMEOUT", "30")),
            )
            try:
                await self._dist_lock.acquire()
                return self
            except TimeoutError:
                # 抢锁超时：Redis 正常，只是锁被别人持有，让上层感知，不降级
                self._dist_lock = None
                raise
            except Exception as exc:
                # 连接失败等：降级到进程内锁，保证对话不中断
                logger.warning(
                    "[user-lock] Redis 不可用，降级为进程内锁 user={} 原因={}",
                    self.user_id, exc,
                )
                self._dist_lock = None

        # 走到这里说明没用分布式锁，用本地锁兜底
        self._local_lock = await _get_local_lock(self.user_id)
        await self._local_lock.acquire()
        self._using_local = True
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        if self._dist_lock is not None:
            await self._dist_lock.release()
        elif self._local_lock is not None:
            self._local_lock.release()
