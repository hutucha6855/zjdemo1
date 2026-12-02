from typing import Any

from app.domain.state import DialogueState
from app.task.action.base import Action, ActionResult
from app.task.action.customer.shared import fetch_order, _build_order_summary


# 订单状态查询
class LookupOrderStatusAction(Action):

    name = 'action_lookup_order_status'

    async def run(self,
                  state: DialogueState,
                  action_args: dict[str, Any]
                  ) -> ActionResult:
        # 从电商后端项目中，查询对应的数据，然后填充到槽位中 ActionResult的slot_updates

        # 先获取订单的编号，从当前的槽位中获取 order_number
        order_number = state.active_task.slots.get("order_number")

        # 根据订单编号，获取订单数据
        data = await fetch_order(order_number)

        if data is None:
            return ActionResult(slot_updates={
                "order_status": "未知",
                "order_summary": "暂时无法查到该订单信息，请稍后再试。",
            })
        else:
            # 获取对应的 order_status 和 order_summary
            # 对应数据中是 status  amount
            return ActionResult(slot_updates={
                "order_status":data.get("status") or data.get("status_desc") or "未知",
                "order_summary":_build_order_summary(data)
            })



