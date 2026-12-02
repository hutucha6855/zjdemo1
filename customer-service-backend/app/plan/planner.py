import json

from langchain_core.output_parsers import JsonOutputParser
from langchain_core.prompts import PromptTemplate

from app.domain.state import DialogueState
from app.history.builder import ChatHistoryBuilder
from app.infrastructure.llm_client import llm
from app.knowledge.intents import KnowledgeIntent
from app.plan.turn_plan import TurnPlan
from app.prompts.loader import load_prompt_template
from app.task.flow.Flows import FlowList


class TurnPlanner:

    async def get_llm_parameters(
            self,
            state:DialogueState,
            flow_list: FlowList,
            knowledge_intents:dict[str,KnowledgeIntent]):

        # 设置调用模型时传入的参数
        # available_flows_json
        # knowledge_intents_json
        # active_task_json
        # interrupted_tasks_json
        # focused_object_json
        # current_conversation
        # user_message

        result_dict = {}

        # available_flows_json
        # 只需要 task任务flows中的 数据，并且不需要 steps
        f_list = []
        for f in flow_list.flows:
            if not f.id.startswith("system_"):
                # 把这个流程允许的槽位名一起给大模型，否则它会自己编字段名
                # （例如把 order_number 写成 order_id，导致 collect 节点永远取不到值）
                f_list.append({
                    "id": f.id,
                    "name": f.name,
                    "description": f.description,
                    "slots": [
                        {"id": slot.id, "label": slot.label, "description": slot.description}
                        for slot in f.slots
                    ],
                })

        result_dict["available_flows_json"] = json.dumps(f_list,ensure_ascii=False)

        # knowledge_intents_json
        # 只需要获取KnowledgeIntent 的id和description
        intents_list = []
        for intent in knowledge_intents.values():
            intents_list.append(
                {"id":intent.id, "description":intent.description}
            )

        result_dict["knowledge_intents_json"] = json.dumps(intents_list, ensure_ascii=False)

        # active_task_json
        if state.active_task is not None:
            result_dict["active_task_json"] = json.dumps(state.active_task.to_dict(), ensure_ascii=False)
        else:
            result_dict["active_task_json"] = "null"

        # interrupted_tasks_json
        if state.interrupted_active_tasks is not None:
            result_dict["interrupted_tasks_json"] = json.dumps([task.to_dict() for task in state.interrupted_active_tasks],ensure_ascii=False)
        else:
            result_dict["interrupted_tasks_json"] = "null"

        # focused_object_json
        if state.focused_object is not None:
            result_dict["focused_object_json"] = json.dumps(state.focused_object.to_dict(), ensure_ascii=False)
        else:
            result_dict["focused_object_json"] = "null"

        # current_conversation
        # 历史的聊天记录
        turns = state.current_session().turns[-10:]

        result_dict["current_conversation"] = ChatHistoryBuilder.build(turns)

        # user_message
        if state.pending_turn is not None and state.pending_turn.user_message is not None:
            result_dict["user_message"] = json.dumps(state.pending_turn.user_message.to_dict(), ensure_ascii=False)
        else:
            result_dict["user_message"] = "null"

        return result_dict

    async def predict(self,
                      state,
                      flow_list: FlowList,
                      knowledge_intents:dict[str,KnowledgeIntent]):
        # 将提示词模板和text文本内容，发送给大模型，用于意图判断

        # 加载模板
        prompt = PromptTemplate.from_template(
            template=load_prompt_template("turn_plan"),
            template_format="jinja2"
        )

        # json输出解释器
        output = JsonOutputParser()

        # 组合成chain
        chain = prompt | llm | output

        # =============获取参数
        parameters = await self.get_llm_parameters(state,flow_list,knowledge_intents)

        # 运行
        res_json = await chain.ainvoke(parameters)

        # 转换成 TurnPlan对象
        turn_plan = TurnPlan.from_dict(res_json)

        return turn_plan




