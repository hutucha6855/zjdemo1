"""Agent 工具层。

把「客服能执行的只读查询」注册成模型可自主调用的工具：
查订单状态、查物流、查商品信息、推荐相似商品。

设计要点：
1. 只读白名单——退款、改地址这类写操作一律不注册，模型再聪明也调不到，
   这是 Agent 安全的第一道闸（自主性只能在只读范围内放开）。
2. 工具的 handler 复用 app/task/action/customer/shared.py 里的 fetch_* 函数，
   不重复实现 HTTP 逻辑；工具层只负责「参数校验 + 结果裁剪 + 错误转文本」。
3. 返回给模型的 observation 必须是短 JSON 字符串——观测结果太长会撑爆上下文，
   也会让模型抓不住重点，所以统一裁剪到 MAX_OBSERVATION_CHARS。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from loguru import logger

from app.task.action.customer.shared import (
    _build_order_summary,
    fetch_logistics,
    fetch_order,
    fetch_product,
)

# 单次观测结果的最大字符数：超过就截断，避免 prompt 膨胀
MAX_OBSERVATION_CHARS = 1200

# 工具参数的最长长度，防止把超长字符串塞进 URL 或日志
MAX_ARG_CHARS = 64


@dataclass(frozen=True)
class AgentTool:
    """一个可被模型调用的工具。"""

    name: str
    description: str
    parameters: dict[str, Any]  # JSON Schema，直接给模型看
    handler: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
    read_only: bool = True  # 标记用途，便于以后审计；注册表只收 True 的


_TOOLS: dict[str, AgentTool] = {}


def register_tool(
    name: str,
    description: str,
    parameters: dict[str, Any],
    read_only: bool = True,
) -> Callable[[Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]], Callable]:
    """装饰器：把一个 async 函数注册成工具。"""

    def decorator(func: Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]) -> Callable:
        if name in _TOOLS:
            raise ValueError(f"工具重名：{name}")
        _TOOLS[name] = AgentTool(
            name=name,
            description=description,
            parameters=parameters,
            handler=func,
            read_only=read_only,
        )
        return func

    return decorator


def _require_arg(args: dict[str, Any], key: str) -> str:
    """取出必填字符串参数并做基本校验，不合法直接抛 ValueError（由调用方转成错误观测）。"""
    value = args.get(key)
    if value is None:
        raise ValueError(f"缺少必填参数 {key}")
    text = str(value).strip()
    if not text:
        raise ValueError(f"参数 {key} 不能为空")
    if len(text) > MAX_ARG_CHARS:
        raise ValueError(f"参数 {key} 过长（上限 {MAX_ARG_CHARS} 字符）")
    return text


def _dump(payload: Any) -> str:
    """把工具结果序列化成给模型看的紧凑 JSON，超长则截断。"""
    text = json.dumps(payload, ensure_ascii=False, default=str)
    if len(text) > MAX_OBSERVATION_CHARS:
        return text[:MAX_OBSERVATION_CHARS] + "...(结果过长已截断)"
    return text


# ============================ 工具定义 ============================


@register_tool(
    name="query_order_status",
    description="根据订单号查询订单当前状态（待付款/待发货/已发货/已完成）与订单概要。",
    parameters={
        "type": "object",
        "properties": {
            "order_id": {"type": "string", "description": "订单号，例如 A20260408002"},
        },
        "required": ["order_id"],
    },
)
async def _query_order_status(args: dict[str, Any]) -> dict[str, Any]:
    order_id = _require_arg(args, "order_id")
    data = await fetch_order(order_id)
    if not data:
        # 查不到不是异常，是「有信息量的观测」，模型可以据此决定重试或转人工
        return {"ok": False, "error": f"未查到订单 {order_id}，请确认订单号是否正确"}
    return {
        "ok": True,
        "order_id": order_id,
        "order": data,
        "summary": _build_order_summary(data),
    }


@register_tool(
    name="query_logistics",
    description="根据订单号查询物流配送信息：物流公司、物流单号、当前配送进度。",
    parameters={
        "type": "object",
        "properties": {
            "order_id": {"type": "string", "description": "订单号，例如 A20260408002"},
        },
        "required": ["order_id"],
    },
)
async def _query_logistics(args: dict[str, Any]) -> dict[str, Any]:
    order_id = _require_arg(args, "order_id")
    data = await fetch_logistics(order_id)
    if not data:
        return {
            "ok": False,
            "error": f"未查到订单 {order_id} 的物流信息，可能是该订单尚未发货或订单号有误",
        }
    return {
        "ok": True,
        "order_id": order_id,
        "logistics_company": data.get("logistics_company") or "未知",
        "tracking_number": data.get("tracking_number") or "未知",
        "status": data.get("status") or data.get("status_desc") or "未知",
    }


@register_tool(
    name="query_product_info",
    description="根据商品 ID 查询商品详情：标题、价格、规格参数等。",
    parameters={
        "type": "object",
        "properties": {
            "product_id": {"type": "string", "description": "商品 ID，例如 SKU100051"},
        },
        "required": ["product_id"],
    },
)
async def _query_product_info(args: dict[str, Any]) -> dict[str, Any]:
    product_id = _require_arg(args, "product_id")
    data = await fetch_product(product_id)
    if not data:
        return {"ok": False, "error": f"未查到商品 {product_id}，请确认商品 ID 是否正确"}
    return {"ok": True, "product_id": product_id, "product": data}


@register_tool(
    name="recommend_similar_products",
    description="根据当前商品 ID 推荐相似商品，用于用户想找替代款或对比时使用。",
    parameters={
        "type": "object",
        "properties": {
            "product_id": {"type": "string", "description": "当前商品 ID"},
        },
        "required": ["product_id"],
    },
)
async def _recommend_similar_products(args: dict[str, Any]) -> dict[str, Any]:
    product_id = _require_arg(args, "product_id")
    data = await fetch_product(product_id)
    if not data:
        return {"ok": False, "error": f"未查到商品 {product_id}，无法推荐相似商品"}
    # 目前电商后端没有推荐接口，先用同类目商品兜底（演示用，真实推荐系统接入后替换）
    return {
        "ok": True,
        "note": "推荐能力为演示兜底：暂返回当前商品信息供对比，真实推荐接口待接入",
        "base_product": data,
    }


# ============================ 对外接口 ============================


def list_tool_specs() -> list[dict[str, Any]]:
    """给模型看的工具清单（OpenAI tool 风格的简化版），只包含只读工具。"""
    return [
        {
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.parameters,
        }
        for tool in _TOOLS.values()
        if tool.read_only
    ]


def tool_names() -> list[str]:
    """工具名列表，用于提示词里做白名单校验。"""
    return [name for name, tool in _TOOLS.items() if tool.read_only]


async def execute_tool(name: str, args: dict[str, Any] | None) -> str:
    """执行工具，任何异常都转成「错误观测」返回给模型，绝不把异常抛到循环外。

    模型拿到错误观测后可以自行决定：换个参数重试、换一个工具、或者放弃并转人工。
    这正是 L2 相比 L1 的关键差别——错误成为模型的输入，而不是流程的终点。
    """
    tool = _TOOLS.get(name)
    if tool is None or not tool.read_only:
        return _dump({"ok": False, "error": f"工具 {name} 不存在或不允许调用"})

    safe_args = args if isinstance(args, dict) else {}
    try:
        result = await tool.handler(safe_args)
    except ValueError as exc:  # 参数问题：模型可以自己改正
        logger.warning("[agent] 工具 {} 参数不合法：{}", name, exc)
        return _dump({"ok": False, "error": str(exc)})
    except Exception as exc:  # 网络/外部接口问题：模型可以换策略
        logger.warning("[agent] 工具 {} 执行失败：{}", name, exc)
        return _dump({"ok": False, "error": f"工具执行失败：{exc.__class__.__name__}"})

    return _dump(result)
