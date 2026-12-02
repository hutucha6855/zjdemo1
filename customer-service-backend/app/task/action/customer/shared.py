import asyncio
import os
from typing import Any
from urllib.parse import quote

import dotenv

from app.infrastructure.http_client import http_client


# 获取电商后端项目的url地址
def _base_url() -> str:
    # 能够读取.env文件
    dotenv.load_dotenv()
    return os.getenv("COMMERCE_API_BASE_URL")

def _extract_data(result: dict | None) -> dict | None:
    data = result.get("data") if isinstance(result, dict) else None
    return data if isinstance(data, dict) else None

# 根据订单编号，查询订单状态信息
async def fetch_order(order_id: str) -> dict | None:
    try:
        r = await http_client.get(f"{_base_url()}/orders/{quote(order_id)}")
        return _extract_data(r.json())
    except Exception:
        return None

# 根据订单编号，查询订单物流信息
async def fetch_logistics(order_id: str) -> dict | None:
    try:
        r = await http_client.get(f"{_base_url()}/orders/{quote(order_id)}/logistics")
        return _extract_data(r.json())
    except Exception:
        return None

# 根据商品id，查询推荐的商品
async def fetch_product(product_id: str) -> dict | None:
    try:
        r = await http_client.get(f"{_base_url()}/products/{quote(product_id)}")
        return _extract_data(r.json())
    except Exception:
        return None


def _build_order_summary(payload: dict[str, Any]) -> str:
    parts = []
    if payload.get("amount"):
        parts.append(f"订单金额 ¥{payload['amount']}")
    items = payload.get("items") or []
    if items:
        titles = [str(item.get("title") or "").strip() for item in items[:2] if item.get("title")]
        if titles:
            parts.append("商品：" + "、".join(titles))
    return "。".join(parts)if parts else ""


# 用于效果演示
if __name__ == '__main__':

    # 订单状态
    # res1 = asyncio.run(fetch_order("A20260405003"))
    # print(res1)
    # print(_build_order_summary(res1))

    # 订单物流信息
    res2 = asyncio.run(fetch_logistics("A20260408002"))
    print(res2)
    print(_build_order_summary(res2))

    # 商品信息
    # res3 = asyncio.run(fetch_product("SKU100051"))
    # print(res3)



