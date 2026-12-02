from typing import Any

from app.domain.messages import BotMessage
from app.domain.state import DialogueState
from app.task.action.base import Action, ActionResult
from app.task.action.customer.shared import fetch_product

# 商品推荐，当前没有实现真正的商品推荐，只是写死了一个固定代码
class RecommendSimilarProductsAction(Action):
    name = "action_recommend_similar_products"

    async def run(self, state: DialogueState, action_args: dict[str, Any]) -> ActionResult:
        # 先获取商品的编号，从当前的槽位中获取 product_id
        product_id = state.active_task.slots.get("product_id")
        label = product_id or "这件商品"

        # 根据订单编号，获取订单物流数据
        data = await fetch_product(product_id)

        if data:
            label = str(data.get("title") or "").strip() or label

        text = (
            f"我已经收到你对\"{label}\"的相似商品推荐需求。"
            "不过当前版本还没有接入正式的推荐系统，稍后可以继续补上这部分能力。"
        )
        return ActionResult(messages=[BotMessage(text=text)])
