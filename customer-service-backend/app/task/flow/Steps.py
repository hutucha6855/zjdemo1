from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Self

from app.task.flow.Links import StepLink, ElseStepLink, ConditionStepLink, StaticStepLink


class StepType(Enum):

    START = "start"
    COLLECT = "collect"
    ACTION = "action"
    END = "end"



# 所有步骤的父类
@dataclass
class Steps:
    id:str
    type:StepType
    next:list[StepLink]|str

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self:
        step_type = data['type']

        clz = FLOW_STEP_TYPE_TO_CLASS[step_type]

        return clz.from_dict(data)

    @staticmethod
    def load_base_fields(step_data: dict[str, Any]) -> dict[str, Any]:
        return {
            'id': step_data['id'],
            'type': StepType(step_data['type']),
            'next': Steps.build_links(step_data['next'])
        }

    @classmethod
    def build_links(cls, link: str | list[dict[str, Any]]) -> list[StepLink]:

        links: list[StepLink] = []
        if isinstance(link, str):
            links.append(StaticStepLink(target=link))  # 非条件边
        else:
            for condition_link in link:
                if "if" in condition_link:
                    links.append(ConditionStepLink(condition=condition_link['if'], target=condition_link['then']))
                else:
                    links.append(ElseStepLink(target=condition_link['else']))

        return links


@dataclass
class ResponseDefinition:
    text: str  # 响应的内容  如果mode是static或者没有，直接将text内容渲染出去  如果mode是rephrase，text内容利用LLM根据prompt提示词改写之后的内容
    mode: str = "static"
    prompt: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "mode": self.mode,
            "prompt": self.prompt,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> Self:
        if not data:
            return cls()
        return cls(
            text=data.get("text", ""),
            mode=data.get("mode", "static"),
            prompt=data.get("prompt"),
        )


@dataclass
class SlotValidation:
    """
    只用对槽位做校验
     """
    condition: str
    failure_response: ResponseDefinition | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "condition": self.condition,
            "failure_response": (self.failure_response.to_dict()
                                 if self.failure_response else None),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> Self | None:
        if not data:
            return None
        return cls(
            condition=data.get("condition", ""),
            failure_response=ResponseDefinition.from_dict(data.get("failure_response")),
        )

# 4类步骤
@dataclass
class StartStep(Steps):
    pass
@dataclass
class EndStep(Steps):
    pass
@dataclass
class ActionStep(Steps):
    action:str
    args:dict
@dataclass
class CollectStep(Steps):
    slot_name:str
    response: ResponseDefinition = field(default_factory=ResponseDefinition)
    validate: SlotValidation | None = None  # 扩展校验机制

    @classmethod
    def from_dict(cls, collect_step_data: dict[str, Any]):
        return cls(
            **Steps.load_base_fields(collect_step_data),
            slot_name=collect_step_data.get('slot_name'),
            response=ResponseDefinition(
                text=collect_step_data['response']['text'],
                mode=collect_step_data['response'].get('mode','static'),
                prompt=collect_step_data['response'].get('prompt')
            ),
            validate=SlotValidation(
                condition=collect_step_data['validate']['condition'],
                failure_response=ResponseDefinition(
                    text=collect_step_data['validate']['failure_response']['text'],
                    mode=collect_step_data['validate'].get('failure_response').get('mode'),
                    prompt=collect_step_data['validate'].get('failure_response').get('prompt')
                ) if collect_step_data['validate'].get('failure_response') else None
            ) if collect_step_data.get('validate') else None
        )


FLOW_STEP_TYPE_TO_CLASS: dict[str, type[Steps]] = {
    "start": StartStep,
    "end": EndStep,
    "collect": CollectStep,
    "action": ActionStep
}

