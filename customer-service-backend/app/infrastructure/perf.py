"""请求级性能埋点。

一次对话从进入接口到返回，各阶段耗时都记在同一个 TurnTrace 上，
最后汇总成一行日志，方便直接看出瓶颈在哪一段。

用法：
    start_trace(sender_id)            # 请求入口开一个计时器
    with stage("planner"):            # 包住要计时的代码块
        ...
    mark(route="knowledge")           # 打一些附加信息
    log_summary()                     # 请求结束打一行汇总

依赖 contextvars：每个请求一个独立上下文，并发时互不干扰，
所以各层函数不需要把 trace 对象一路当参数传。
"""
from __future__ import annotations

import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Iterator

from loguru import logger

# 单阶段默认告警阈值（毫秒）：超过就打一条 WARNING，方便快速定位慢在哪
DEFAULT_SLOW_MS = 3000


@dataclass
class TurnTrace:
    trace_id: str
    sender_id: str = ""
    started_at: float = field(default_factory=time.perf_counter)
    stages: dict[str, float] = field(default_factory=dict)  # 阶段名 -> 累计毫秒
    info: dict[str, Any] = field(default_factory=dict)  # 附加上下文：路由、命中数等

    def record(self, name: str, ms: float) -> None:
        # 同名阶段累加：一次请求里检索可能被调多次
        self.stages[name] = round(self.stages.get(name, 0.0) + ms, 1)

    def set(self, key: str, value: Any) -> None:
        self.info[key] = value

    @property
    def total_ms(self) -> float:
        # 从 start_trace 到当前时刻的总耗时
        return round((time.perf_counter() - self.started_at) * 1000, 1)

    def summary(self) -> str:
        stages = " ".join(f"{name}={ms}ms" for name, ms in self.stages.items())
        info = " ".join(f"{k}={v}" for k, v in self.info.items())
        return f"trace={self.trace_id} sender={self.sender_id} total={self.total_ms}ms | {stages} | {info}"


_trace: ContextVar[TurnTrace | None] = ContextVar("turn_trace", default=None)


def start_trace(sender_id: str = "") -> TurnTrace:
    """在请求入口调用，开启一次计时。"""
    trace = TurnTrace(trace_id=uuid.uuid4().hex[:8], sender_id=sender_id)
    _trace.set(trace)
    return trace


def get_trace() -> TurnTrace | None:
    """取当前请求的 trace，没有则返回 None。"""
    return _trace.get()


def mark(**kwargs: Any) -> None:
    """给当前 trace 打附加信息（路由、命中数、是否降级等），没有 trace 时静默跳过。"""
    trace = _trace.get()
    if trace is None:
        return
    for key, value in kwargs.items():
        trace.set(key, value)


@contextmanager
def stage(name: str, slow_ms: float = DEFAULT_SLOW_MS) -> Iterator[None]:
    """统计一个代码块的耗时。

    slow_ms 可以按阶段调整：比如大模型生成本来就慢，阈值应该放宽，
    否则每次都会刷警告，反而掩盖真正的问题。
    """
    start = time.perf_counter()
    try:
        yield
    finally:
        # 放在 finally 里，异常路径也能记上耗时
        ms = (time.perf_counter() - start) * 1000
        trace = _trace.get()
        if trace is not None:
            trace.record(name, ms)
        if ms >= slow_ms:
            logger.warning("[perf] {} 耗时 {:.0f}ms，超过 {:.0f}ms 阈值", name, ms, slow_ms)


def log_summary() -> None:
    """在请求结束时打一行汇总日志。"""
    trace = _trace.get()
    if trace is None:
        return
    logger.info("[perf] {}", trace.summary())
