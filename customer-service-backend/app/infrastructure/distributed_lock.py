"""基于 Redis 的分布式锁（跨进程 / 跨实例互斥）。

与进程内 asyncio.Lock 的区别：
- asyncio.Lock 只在单进程有效，多实例时每个进程各有一把锁，拦不住彼此；
- Redis 是所有实例共享的中心节点，SET 成功者才持锁，天然跨进程互斥。

三个必须原子的操作：
1. 抢锁：SET key token NX EX ttl —— 一条命令完成"不存在才设置 + 设过期时间"，
   不能拆成 SETNX + EXPIRE 两步，否则两步之间进程崩溃会造成永不过期的死锁。
2. 续期：Lua 脚本先比对 token 一致再 EXPIRE，防止把别人的锁续期。
3. 释放：Lua 脚本先比对 token 一致再 DEL，防止误删别人的锁。

token 用 uuid4：它是"这把锁是我的"凭据。
"""

import asyncio
import uuid
from contextlib import asynccontextmanager
from typing import AsyncIterator

from loguru import logger

from app.infrastructure.redis_client import aioredis, get_redis

# 只删自己持有的锁：token 不一致说明锁已过期且被别人抢走，此时不能删
_RELEASE_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
else
    return 0
end
"""

# 只续期自己持有的锁
_RENEW_SCRIPT = """
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('expire', KEYS[1], ARGV[2])
else
    return 0
end
"""


class DistributedLock:
    """按 key 粒度互斥的 Redis 锁，用法：async with lock: ..."""

    def __init__(
        self,
        key: str,
        *,
        ttl: int = 30,          # 锁的过期时间（秒），兜底防死锁
        renew_interval: int = 10,  # 看门狗续期间隔（秒），须小于 ttl
        retry_interval: float = 0.05,
        acquire_timeout: float = 30.0,
        client: aioredis.Redis | None = None,
    ):
        self.key = key
        self.ttl = ttl
        self.renew_interval = renew_interval
        self.retry_interval = retry_interval
        self.acquire_timeout = acquire_timeout
        self._redis = client or get_redis()
        self._token = uuid.uuid4().hex
        self._renew_task: asyncio.Task | None = None

    async def acquire(self) -> bool:
        """抢锁；成功返回 True，超时返回 False。等待期间让出事件循环。"""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.acquire_timeout

        while loop.time() < deadline:
            # NX：仅当 key 不存在时设置；EX：同时设置秒级过期。一条命令原子完成。
            ok = await self._redis.set(self.key, self._token, nx=True, ex=self.ttl)
            if ok:
                self._start_watchdog()
                logger.debug("[dist-lock] acquired key={} token={}", self.key, self._token[:8])
                return True
            await asyncio.sleep(self.retry_interval)

        logger.warning("[dist-lock] acquire timeout key={} timeout={}s", self.key, self.acquire_timeout)
        return False

    def _start_watchdog(self) -> None:
        """启动后台续期任务。LLM 调用可能超过 ttl，没有续期会导致锁提前过期。"""
        self._renew_task = asyncio.create_task(self._watchdog(), name=f"lock-renew:{self.key}")

    async def _watchdog(self) -> None:
        try:
            while True:
                await asyncio.sleep(self.renew_interval)
                result = await self._redis.eval(
                    _RENEW_SCRIPT, 1, self.key, self._token, str(self.ttl)
                )
                if not result:
                    # 续期失败说明锁已不属于自己（过期被抢或 Redis 异常），停止续期
                    logger.warning("[dist-lock] renew failed key={}，停止续期", self.key)
                    return
        except asyncio.CancelledError:
            return
        except Exception as exc:
            logger.warning("[dist-lock] watchdog error key={}: {}", self.key, exc)

    async def release(self) -> None:
        """释放锁：先停看门狗，再用 Lua 校验 token 后删除。"""
        if self._renew_task is not None:
            self._renew_task.cancel()
            try:
                await self._renew_task
            except asyncio.CancelledError:
                pass
            self._renew_task = None

        try:
            await self._redis.eval(_RELEASE_SCRIPT, 1, self.key, self._token)
        except Exception as exc:
            logger.warning("[dist-lock] release error key={}: {}", self.key, exc)

    async def __aenter__(self) -> "DistributedLock":
        acquired = await self.acquire()
        if not acquired:
            # 抛异常让上层能感知"没抢到锁"，避免误以为已互斥而继续执行
            raise TimeoutError(f"获取分布式锁超时: {self.key}")
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self.release()


@asynccontextmanager
async def distributed_lock(key: str, **kwargs) -> AsyncIterator[None]:
    """函数式用法：async with distributed_lock(key): ..."""
    lock = DistributedLock(key, **kwargs)
    async with lock:
        yield
