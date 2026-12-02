import json

from langchain_core.output_parsers import JsonOutputParser, StrOutputParser
from langchain_core.prompts import PromptTemplate

from app.domain.messages import BotMessage
from app.domain.state import DialogueState
from app.history.builder import ChatHistoryBuilder
from app.infrastructure.llm_client import llm
from app.plan.turn_plan import ClarifyReason
from app.prompts.loader import load_prompt_template


class ClarifyResponser:
    """
    意图澄清响应器(把响应内容给用户展示)
    """

    async def respond(self,
                      reason: ClarifyReason,
                      state: DialogueState
                      ) -> list[BotMessage]:

        # 1、根据错误代码信息，得到对应的 文本回复内容
        clarify_message = self._build_base_script(reason,state)

        # 2、加载提示词模板
        template = PromptTemplate.from_template(
            load_prompt_template("clarify_respond"),
            template_format="jinja2")

        # 3、提供模板需要的参数
        # reason
        # clarify_message
        # focused_object
        # history
        # user_message

        # 处理聚焦的对象
        if state.focused_object is None:
            str_focused_object = "null"
        else:
            str_focused_object = json.dumps(state.focused_object.to_dict(),ensure_ascii=False)

        # 处理用户发送的消息
        str_user_message = "null"
        if state.pending_turn is not None and state.pending_turn.user_message is not None:
            str_user_message = json.dumps(state.pending_turn.user_message.to_dict(),ensure_ascii=False)

        # 处理历史数据
        str_history = ChatHistoryBuilder.build(state.current_session().turns[-10:])

        params = {
            "reason": reason.value,
            "clarify_message":clarify_message,
            "focused_object":str_focused_object,
            "history":str_history,
            "user_message":str_user_message
        }

        # 4、组合成chain，并调用
        chain =  template | llm | StrOutputParser()

        result = await chain.ainvoke(params)

        # 5、返回结果
        print("大模型对澄清提示美化后的结果：",result)

        return [BotMessage(text=result)]


    def _build_base_script(self, reason: ClarifyReason, state: DialogueState) -> str:
        if reason is ClarifyReason.MULTIPLE_TRACKS:
            return "你这次同时提到了多个方向。我们先处理一个，你想先办业务还是先咨询信息呢？"

        if reason is ClarifyReason.MISSING_FOCUSED_OBJECT:
            return "请先发送你想咨询的对象，我再继续帮你看。"

        if reason is ClarifyReason.MISSING_KNOWLEDGE_INTENT:
            return "你是想了解商品信息、订单信息，还是售后配送规则呢？"

        if reason is ClarifyReason.MISSING_TRACK:
            return "你是想先处理业务问题，还是先咨询信息呢？"

        if reason is ClarifyReason.MISSING_TASK_COMMANDS:
            return "你这次是想办理什么业务呢？比如查订单、查物流，或者申请退款。"

        if reason is ClarifyReason.OBJECT_REQUIRES_INTENT:
            focused_object = state.focused_object
            if focused_object is not None and focused_object.type == "order":
                return "我已经收到这个订单了。你想查订单状态、查物流，还是申请退款呢？"
            if focused_object is not None and focused_object.type == "product":
                return "我已经收到这个商品了。你想了解它的商品信息、发货情况，还是售后相关问题呢？"

        return "我还需要再确认一下你的意思，你可以换个更具体的说法告诉我。"