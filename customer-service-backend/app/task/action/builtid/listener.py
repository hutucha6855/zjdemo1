from typing import Any

from app.domain.state import DialogueState
from app.task.action.base import Action, ActionResult


class ActionListener(Action):

    name = "action_listen"

    async def run(self,
            state: DialogueState,
            action_args: dict[str, Any]) -> ActionResult:
        pass

