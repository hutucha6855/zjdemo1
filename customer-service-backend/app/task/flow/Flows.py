from dataclasses import dataclass

from app.task.flow.Slots import Slot
from app.task.flow.Steps import Steps, StartStep


@dataclass
class Flow():
    id:str
    name:str
    description:str
    steps:list[Steps]
    slots:list[Slot]

    def get_start_step(self) -> StartStep | None:

        for step in self.steps:
            if isinstance(step, StartStep):
                return step

        return None

    def get_step_by_id(self, step_id: str) -> Steps | None:

        for step in self.steps:
            if step.id == step_id:
                return step

        return None

# 整个文件的对象
@dataclass
class FlowList:
    slots:list[Slot]
    flows:list[Flow]

    def get_flow_by_id(self, flow_id: str) -> Flow | None:

        for flow in self.flows:
            if flow.id == flow_id:
                return flow
        return None



