import json
import os

import dotenv
from langchain_core.output_parsers import StrOutputParser
from langchain_core.prompts import PromptTemplate

from app.domain.messages import BotMessage
from app.domain.state import DialogueState
from app.history.builder import ChatHistoryBuilder
from app.infrastructure.http_client import http_client
from app.infrastructure.llm_client import llm
from app.knowledge.intents import KnowledgeIntent
from app.knowledge.rag import RetrievedChunk, get_retriever
from app.infrastructure.perf import mark, stage
from app.prompts.loader import load_prompt_template
from app.task.flow.Flows import FlowList


class KnowledgeHandler:

    def __init__(
            self,
            knowledge_intents: dict[str, KnowledgeIntent]):
        self.knowledge_intents = knowledge_intents

    async def handle(self, intents: list[str], state:DialogueState) -> list[BotMessage]:

        dotenv.load_dotenv()

        # intents 大模型返回的数据，需要用到的KnowledgeIntent的ID
        # state 状态
        list_botmessages = []

        for intent in intents:
            knowledge_intent  = self.knowledge_intents[intent]

            # 判断其 provider_ids
            provider_ids = knowledge_intent.provider_ids

            for provider_id in provider_ids:
                # 循环判断
                if provider_id.startswith("rag."):
                    # RAG 问答：向量检索召回资料 -> 拼接上下文 -> 大模型基于资料生成
                    list_botmessages.append(await self._handle_rag(knowledge_intent, state))
                elif provider_id == "faq.default":
                    # FAQ 精确匹配暂未实现，这里跳过，避免和 rag 分支重复回复同一条消息
                    continue
                elif provider_id == "api.product":
                    # 要查询商品信息

                    # 判读是否有商品id
                    product_id = None

                    # 获取卡片对象中的值
                    focused_object = state.focused_object
                    if focused_object is not None and focused_object.type == "product" and focused_object.id is not None:
                        product_id = focused_object.id

                    if product_id is None and state.active_task is not None:
                        product_id = state.active_task.slots.get("product_id",None)

                    if product_id is None:
                        # 两个位置中，都没有获取到商品id
                        list_botmessages.append(BotMessage(text="请输入商品id"))
                    else:
                        # 直接查询电商后端项目的api，根据商品id，查询对应的商品信息
                        product_info = await http_client.get(os.getenv("COMMERCE_API_BASE_URL") + "/products/" + product_id)

                        # 获取其中的data数据
                        data = json.loads(product_info.text)["data"]

                        # 加载提示词模板，设置参数，调用大模型
                        template = PromptTemplate.from_template(load_prompt_template("knowledge_respond"),template_format="jinja2")

                        chain = template | llm | StrOutputParser()

                        # 调用
                        result = await chain.ainvoke({
                            "knowledge_content":{"商品信息":data},
                            "history": ChatHistoryBuilder.build(state.current_session().turns[-10:]),
                            "user_message": state.pending_turn.user_message.to_dict(),
                        })

                        # 用于返回结果
                        list_botmessages.append(BotMessage(text=result))

                elif provider_id == "api.order":
                    # 要查询订单信息

                    # 判读是否有订单id
                    order_id = None

                    # 获取卡片对象中的值
                    focused_object = state.focused_object
                    if focused_object is not None and focused_object.type == "order" and focused_object.id is not None:
                        order_id = focused_object.id

                    if order_id is None and state.active_task is not None:
                        order_id = state.active_task.slots.get("order_number", None)

                    if order_id is None:
                        # 两个位置中，都没有获取到订单id
                        list_botmessages.append(BotMessage(text="请输入订单id"))
                    else:
                        # 直接查询电商后端项目的api，根据订单id，查询对应的订单信息
                        order_info = await http_client.get(
                            os.getenv("COMMERCE_API_BASE_URL") + "/orders/" + order_id)

                        # 获取其中的data数据
                        order_info_data = json.loads(order_info.text)["data"]

                        # 查询订单状态信息
                        order_status = await http_client.get(
                            os.getenv("COMMERCE_API_BASE_URL") + "/orders/" + order_id + "/status")

                        # 获取其中的data数据
                        order_status_data = json.loads(order_status.text)["data"]

                        # 查询物流状态信息
                        order_logistics = await http_client.get(
                            os.getenv("COMMERCE_API_BASE_URL") + "/orders/" + order_id + "/logistics")

                        # 获取其中的data数据
                        order_logistics_dict = json.loads(order_logistics.text)
                        if "data" in order_logistics_dict.keys():
                            order_logistics_data = order_logistics_dict["data"]
                        else:
                            order_logistics_data = order_logistics_dict["detail"]

                        # 加载提示词模板，设置参数，调用大模型
                        template = PromptTemplate.from_template(load_prompt_template("knowledge_respond"),
                                                                template_format="jinja2")

                        chain = template | llm | StrOutputParser()

                        # 调用
                        result = await chain.ainvoke({
                            "knowledge_content": {
                                "订单信息": order_info_data,
                                "订单状态信息":order_status_data,
                                "订单物流信息":order_logistics_data,
                            },
                            "history": ChatHistoryBuilder.build(state.current_session().turns[-10:]),
                            "user_message": state.pending_turn.user_message.to_dict(),
                        })

                        # 用于返回结果
                        list_botmessages.append(BotMessage(text=result))
                else:
                    pass


        return list_botmessages

    async def _handle_rag(self, knowledge_intent: KnowledgeIntent, state: DialogueState) -> BotMessage:
        """RAG 问答：检索 -> 拼上下文 -> 大模型生成 -> 附带来源。"""

        # 1. 取用户当前这句话作为检索 query
        query = ""
        if state.pending_turn is not None and state.pending_turn.user_message.text:
            query = state.pending_turn.user_message.text.strip()

        if not query:
            return BotMessage(text="请描述一下你想咨询的问题，比如机型、配置或价格。")

        # 2. 意图上配置的知识库，用于在 Milvus 中按 kb_id 过滤
        kb_id = knowledge_intent.knowledge_base_ids[0] if knowledge_intent.knowledge_base_ids else None

        # 3. 向量检索（BGE 编码 + Qdrant 往返，正常在 200ms 内）
        with stage("rag_retrieve"):
            chunks = await get_retriever().aretrieve(query, kb_id=kb_id)

        # 记录召回条数：0 说明走了兜底，日志里能直接看出是"没检索到"还是"生成慢"
        mark(rag_hits=len(chunks))

        # 4. 没有命中任何资料时直接兜底，不调用大模型，避免编造
        if not chunks:
            mark(rag="miss")
            return BotMessage(
                text="这个问题我在现有的商品资料里没有查到。方便补充一下具体的机型或配置吗？"
                     "你也可以联系人工客服进一步确认。"
            )

        # 5. 组装上下文并调用大模型
        session = state.current_session()
        history = ChatHistoryBuilder.build(session.turns[-10:]) if session is not None else ""

        template = PromptTemplate.from_template(
            load_prompt_template("knowledge_respond"),
            template_format="jinja2",
        )
        chain = template | llm | StrOutputParser()

        # 生成回复本身就在 3-8 秒量级，阈值放宽到 8 秒，只在明显异常时才告警
        with stage("rag_generate", slow_ms=8000):
            result = await chain.ainvoke({
                "knowledge_content": self._format_context(chunks),
                "history": history,
                "user_message": state.pending_turn.user_message.to_dict(),
            })

        return BotMessage(
            text=result,
            sources=[chunk.to_source() for chunk in chunks],
        )

    @staticmethod
    def _format_context(chunks: list[RetrievedChunk]) -> str:
        """把召回片段拼成带编号的上下文，编号方便模型在答案里引用。"""
        blocks = []
        for index, chunk in enumerate(chunks, 1):
            blocks.append(f"[{index}]\n{chunk.text}")
        return "\n\n".join(blocks)
