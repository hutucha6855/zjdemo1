"""异步 Redis 客户端（进程内单例）。

用途：分布式锁、会话状态缓存等。连接池由 redis-py 自己维护，
这里只负责按 .env 配置初始化一次，并提供统一的获取入口。
"""

import os

import redis.asyncio as aioredis

_redis: aioredis.Redis | None = None


def init_redis() -> aioredis.Redis:
    """在 FastAPI lifespan 中调用一次；重复调用返回同一个实例。"""
    global _redis
    if _redis is None:
        host = os.getenv("REDIS_HOST", "127.0.0.1")
        port = int(os.getenv("REDIS_PORT", "6379"))
        password = os.getenv("REDIS_PASSWORD") or None
        db = int(os.getenv("REDIS_DB", "0"))

        _redis = aioredis.Redis(
            host=host,
            port=port,
            db=db,
            password=password,
            decode_responses=True,
            # 本机 Redis 版本较老不支持 RESP3，显式用 RESP2 避免警告
            protocol=2,
            # socket 保持活跃，避免长时间空闲后被中间设备断开
            socket_keepalive=True,
            health_check_interval=30,
        )
    return _redis


def get_redis() -> aioredis.Redis:
    """取客户端；未初始化时按配置懒初始化。"""
    if _redis is None:
        return init_redis()
    return _redis


async def close_redis() -> None:
    """应用关闭时释放连接池。"""
    global _redis
    if _redis is not None:
        await _redis.aclose()
        _redis = None
