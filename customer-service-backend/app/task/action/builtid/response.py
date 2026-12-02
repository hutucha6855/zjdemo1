import json
from typing import Any

from jinja2 import Template
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import PromptTemplate

from app.domain.messages import BotMessage
from app.domain.state import DialogueState
from app.history.builder import ChatHistoryBuilder
from app.infrastructure.llm_client import llm
from app.task.action.base import Action, ActionResult





class ActionResponse(Action):

    name = "action_response"

    async def run(self,
            state: DialogueState,
            action_args: dict[str, Any]
            ) -> ActionResult:
        # 根据不同的mode，分别处理数据
        # 如果是没有mode，或者是static，则填充参数的值，然后直接返回 BotMessage
        mode = action_args.get("mode","static")

        if mode == "static":
            response_text = self.get_text(state,action_args)

            # 直接放到BotMessage中返回
            return ActionResult(messages = [BotMessage(text=response_text)])

        # 如果是 rephrase 或者 generate，需要将 提示词模板 和对应的参数，调用大模型，将结果返回
        # history  user_message  current_response
        else:
            # 获取处理后的，要回复的内容
            response_text = self.get_text(state, action_args)
            # 再获取模板对象
            prompt = action_args.get("prompt","")
            prompt_template = PromptTemplate.from_template(prompt,template_format="jinja2")

            # 形成调用链
            chain = prompt_template | llm | StrOutputParser()

            # 处理参数
            user_message_str = ""
            if (state.pending_turn is not None and
                    state.pending_turn.user_message is not None):
                user_message_str = ChatHistoryBuilder.process_user_message(state.pending_turn.user_message)

            history = ChatHistoryBuilder.build(state.current_session().turns[-10:])

            # 运行chain
            bot_messages = await chain.ainvoke({
                "history":history,
                "user_message":user_message_str,
                "current_response":response_text
            })

            return ActionResult(messages = [BotMessage(text=bot_messages)])



    # 处理文本，并填充对应的参数值
    def get_text(self,state, action_args) -> str:

        # 得到配置文件中要回复的文本信息
        text = action_args.get("text", "")

        # 可以使用 template方式，将对应的数据进行加载
        response_text = Template(text).render(
            slots=state.active_task.slots if state.active_task else {},
            context=state.active_system_task if state.active_task else {}
        )
        return response_text