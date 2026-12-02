from typing import Any

from app.domain.state import DialogueState
from app.task.action.base import Action, ActionResult
from app.task.action.customer.shared import fetch_logistics, _build_order_summary


class LookupLogisticsAction(Action):
    name = "action_lookup_logistics"

    async def run(self, state: DialogueState, action_args: dict[str, Any]) -> ActionResult:

        # 先获取订单的编号，从当前的槽位中获取 order_number
        order_number = state.active_task.slots.get("order_number")

        # 根据订单编号，获取订单物流数据
        data = await fetch_logistics(order_number)

        if data is None:
            return ActionResult(slot_updates={
                "logistics_company": "未知",
                "tracking_number": "未知",
                "logistics_status":"暂时无法查到物流信息，请稍后再试。"
            })
        else:
            # 获取对应的 logistics_company tracking_number和 logistics_status
            # 对应数据中是 logistics_company   tracking_number  status status_desc
            return ActionResult(slot_updates={
                "logistics_company": data.get("logistics_company")  or "未知",
                "tracking_number": data.get("tracking_number")  or "未知",
                "logistics_status": data.get("status") or data.get("status_desc") or "未知"
            })