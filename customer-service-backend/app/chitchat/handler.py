import asyncio

from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import PromptTemplate
from loguru import logger

from app.domain.messages import BotMessage
from app.domain.state import DialogueState
from app.history.builder import ChatHistoryBuilder
from app.infrastructure.llm_client import llm
from app.infrastructure.local_llm_client import (
    LOCAL_CHITCHAT_SYSTEM_PROMPT,
    get_local_llm,
    get_local_llm_config,
    is_local_llm_enabled,
)
from app.infrastructure.perf import mark, stage
from app.prompts.loader import load_prompt_template


# 闲聊的处理

# 双模型分流：
#   闲聊轨道 -> 本地 Qwen3-0.6B（便宜、够用、不占用远程额度）
#   其他轨道 -> 远程 DeepSeek（llm_client 里的 llm）
# 本地模型异常时自动降级回远程模型，保证闲聊不会因为本地环境问题而挂掉。
class ChitChatHandler:

    def __init__(self, use_local: bool | None = None):
        # 允许构造时显式覆盖（方便测试）；不传就读 .env 里的 LOCAL_LLM_ENABLED
        self.use_local = is_local_llm_enabled() if use_local is None else use_local

    async def handle(self, state: DialogueState):
        # 加载提示词模板（两条链路共用同一个模板，保证回复风格一致）
        prompt_template = PromptTemplate.from_template(load_prompt_template("chitchat_respond"),template_format="jinja2")

        # 模板变量：最近 10 轮对话历史 + 用户当前这句话
        variables = {
            "history":ChatHistoryBuilder.build(state.current_session().turns[-10:]),
            "user_message":state.pending_turn.user_message.to_dict()
        }

        # 走本地小模型
        if self.use_local:
            try:
                # 本地 0.6B 小模型用标准对话结构更稳：人设走 system，用户原话走 user。
                # 不直接复用整段 jinja2 模板，因为小模型容易把"助手回复："当成续写指令而复述用户原话。
                user_text = state.pending_turn.user_message.text or ""
                history_text = ChatHistoryBuilder.build(state.current_session().turns[-10:])
                user_content = f"对话历史：\n{history_text}\n\n用户说：{user_text}" if history_text else user_text

                # 推理是同步阻塞的 CPU 计算，achat 内部已丢到线程池；这里再加一层超时保护
                with stage("chitchat_local", slow_ms=6000):
                    result = await asyncio.wait_for(
                        get_local_llm().achat(LOCAL_CHITCHAT_SYSTEM_PROMPT, user_content),
                        timeout=get_local_llm_config().timeout,
                    )

                if result:
                    mark(chitchat_model="local")
                    return [BotMessage(text=result)]

                # 模型只生成了空白内容，当作失败处理，往下走降级
                mark(chitchat_model="local_empty")
                logger.warning("本地闲聊模型返回空内容，降级到远程模型")
            except Exception as exc:
                # 模型加载失败、推理超时、内存不足等都捕获，绝不让闲聊链路报错
                mark(chitchat_model="degraded")
                logger.exception("本地闲聊模型调用失败，降级到远程模型：{}", exc)

        # 降级路径：与改造前完全一致的远程 DeepSeek 调用
        chain = prompt_template | llm | StrOutputParser()

        with stage("chitchat_remote"):
            result = await chain.ainvoke(variables)

        return [BotMessage(text=result)]
