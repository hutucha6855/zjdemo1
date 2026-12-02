"""Agent 相关配置。

全部从环境变量读取，带默认值：
- AGENT_ENABLED：总开关。设为 false 时完全回退到改动前的「多意图就澄清」行为。
- AGENT_MAX_STEPS：单次请求最多允许几轮「思考-调工具」。
- AGENT_TOOL_TIMEOUT：单个工具调用的超时秒数，超时转成错误观测交给模型决策。
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache


def _env_bool(key: str, default: bool) -> bool:
    raw = os.getenv(key)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class AgentConfig:
    enabled: bool
    max_steps: int
    tool_timeout: float


@lru_cache(maxsize=1)
def get_agent_config() -> AgentConfig:
    return AgentConfig(
        enabled=_env_bool("AGENT_ENABLED", True),
        # 5 轮足够覆盖「查订单 → 查物流 → 判断 → 答复」这类链路，再大就是失控信号
        max_steps=max(1, int(os.getenv("AGENT_MAX_STEPS", "5"))),
        tool_timeout=float(os.getenv("AGENT_TOOL_TIMEOUT", "15")),
    )
