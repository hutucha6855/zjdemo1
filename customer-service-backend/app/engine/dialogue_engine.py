import os
import time

from loguru import logger

from app.agent import ReActAgent, get_agent, get_agent_config
from app.chitchat.handler import ChitChatHandler
from app.clarify.responder import ClarifyResponser
from app.domain.messages import UserMessage, ProcessResult, BotMessage, MessageType, FocusedObject
from app.domain.state import DialogueState
from app.infrastructure.perf import mark, stage
from app.knowledge.handler import KnowledgeHandler
from app.knowledge.intents import KNOWLEDGE_INTENTS
from app.plan.planner import TurnPlanner
from app.plan.turn_plan import ClarifyReason
from app.plan.validator import TurnPlanValidator
from app.task.command.commands import SetSlotsCommand, Command
from app.task.command.processor import CommandProcessor
from app.task.flow.Flows import FlowList
from app.task.flow.Loader import Loader
from app.task.flow.Steps import CollectStep
from app.task.flow.executor import FlowExecutor
from app.task.handler import TaskHandler


# 模块级单例，配合 DialogueEngine.get_dialogue_engine() 使用
_dialogue_engine: "DialogueEngine | None" = None


class DialogueEngine:
    """占位实现：暂不做任何对话逻辑，仅回固定话术，用于打通 web 层链路。下一节将替换为真正的引擎。"""

    def __init__(self,
                 turn_planner:TurnPlanner,
                 task_handler:TaskHandler,
                 knowledge_handler:KnowledgeHandler,
                 chitchat_handler:ChitChatHandler,
                 turn_plan_validator:TurnPlanValidator,
                 clarify_responser:ClarifyResponser,
                 agent:ReActAgent | None = None
                 ):
        self.turn_planner = turn_planner
        self.task_handler = task_handler
        self.knowledge_handler = knowledge_handler
        self.chitchat_handler = chitchat_handler
        self.turn_plan_validator = turn_plan_validator
        self.clarify_responser = clarify_responser
        # Agent 是可选的：为 None 或配置关闭时，多意图仍然走原来的澄清流程
        self.agent = agent


    # 获取engine对象方法（单例：YAML 只需加载一次，HTTP 和 WebSocket 共用）
    @staticmethod
    def get_dialogue_engine():
        global _dialogue_engine

        if _dialogue_engine is None:
            # 用相对于本项目文件的绝对路径，不再依赖启动时的工作目录
            project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
            flow_config_dir = os.path.join(project_root, "flow_config") + os.sep

            _dialogue_engine = DialogueEngine(
                turn_planner=TurnPlanner(),
                task_handler=TaskHandler(
                    CommandProcessor(),
                    Loader.load_many_yml(file_path=flow_config_dir),
                    FlowExecutor(),
                ),
                knowledge_handler=KnowledgeHandler(KNOWLEDGE_INTENTS),
                chitchat_handler=ChitChatHandler(),
                turn_plan_validator=TurnPlanValidator(),
                clarify_responser=ClarifyResponser(),
                agent=get_agent() if get_agent_config().enabled else None
            )

        return _dialogue_engine

    async def process_message(
            self,
            state: DialogueState,
            user_message:UserMessage) -> ProcessResult:

        # 获取当前会话，更新会话的最后一次活跃时间
        self.process_session(state)

        # 开启一个新的turn
        state.start_turn(user_message)

        # 根据消息类型，分别处理   text  object
        # text类型的 需要进行意图判断 使用llm
        # object类型的  不需要进行意图判断

        # 机器人返回的消息列表
        # bot_message_list = []

        if user_message.type is MessageType.TEXT:
            # 如果是文本数据，则调用大模型进行处理
            bot_message_list = await self._handle_text_message(state)

            # llm会返回4个结果    task任务    know问答    chat闲聊     其他
            # 提示词模板
        else:
            # 如果是对象数据，则进行处理
            # 不会调用LLL 去路由对应的轨道（消息类型是对象的话，明确了，要做的事）接收卡片内容，处理卡片内容
            state.set_focused_object(user_message.object)
            bot_message_list = await self._handle_object_message(
                user_message.object,
                state,
                self.task_handler.flows_list)

        # 4. 更新到pending_turn
        state.pending_turn.bot_messages = bot_message_list

        # 5. 提交pending_turn
        state.commit_pending_turn()

        return ProcessResult(
            sender_id=user_message.sender_id,
            message_id=user_message.message_id,
            messages=bot_message_list,
    )

    # 处理当前会话
    def process_session(self,state: DialogueState):

        # 获取当前的session
        session = state.current_session()

        # 如果为空，则创建一个新的session
        if session is None:
            state.start_session()
        else:
            # 判断是否超时
            now = time.time()

            if (now - session.started_at) / 60 / 60 > 1:
                # 已经超过了60分钟
                state.close_session()
                # 重置session数据
                state.reset_running_state_for_new_session()
                # 开启新的session
                state.start_session()
            else:
                # 更新最后一次活跃时间
                session.last_activity_at = now


    # 处理text的文本数据
    async def _handle_text_message(self,state: DialogueState):
        # 将提示词模板和text文本内容，发送给大模型，用于意图判断
        # 这一步是一次完整的 LLM 调用，通常占总耗时的大头，单独计时
        with stage("planner"):
            turn_plan = await self.turn_planner.predict(
                state,
                self.task_handler.flows_list,
                self.knowledge_handler.knowledge_intents)

        print("运行完的结果为:",turn_plan)

        # 记录路由结果，汇总日志里能一眼看出这次走了哪条轨道
        mark(route=",".join(turn_plan.activated_tracks()) or "none")

        # 对数据进行校验
        validate_result = self.turn_plan_validator.validate(
            turn_plan,
            state,
            self.task_handler.flows_list,
            self.knowledge_handler.knowledge_intents
        )

        # 对验证结果进行处理
        if not validate_result.valid:
            # 记录澄清原因，便于统计"有多少请求卡在校验环节"
            mark(clarify=validate_result.reason.value if validate_result.reason else "unknown")

            # 【L2 接入点】多意图场景先交给 Agent 自主编排
            # 原逻辑：一句话里有多个诉求 → 只能反问"先办哪个"
            # 新逻辑：让 Agent 自己拆解、多次调工具、汇总回答；搞不定再回落澄清
            # 多意图有两种校验失败形态，都要接管：
            #   MULTIPLE_TRACKS     —— task / knowledge / chitchat 同时命中多个轨道
            #   MULTIPLE_TASK_FLOWS —— 单个 task 里塞了多个 start_flow（实测高频形态）
            if validate_result.reason in (ClarifyReason.MULTIPLE_TRACKS, ClarifyReason.MULTIPLE_TASK_FLOWS):
                agent_messages = await self._try_agent(state)
                if agent_messages is not None:
                    return agent_messages

            # 如果校验失败了，则进行澄清回复（这里也会调一次 LLM）
            with stage("clarify"):
                return await self.clarify_responser.respond(
                    validate_result.reason,
                    state,
                )

        # 调用方法，处理数据
        if turn_plan.task is not None:
            with stage("task"):
                return await self.task_handler.handle(turn_plan.task.commands, state)

        if turn_plan.knowledge is not None:
            # 问答流程
            mark(intents=",".join(turn_plan.knowledge.intents))
            with stage("knowledge"):
                return await self.knowledge_handler.handle(turn_plan.knowledge.intents, state)

        if turn_plan.chitchat is not None:

            # 闲聊流程
            with stage("chitchat"):
                return  await self.chitchat_handler.handle(state)

        print("状态聚合根的值为：",state)

        return [BotMessage(text="意图判断成功")]

    async def _try_agent(self, state: DialogueState) -> list[BotMessage] | None:
        """多意图时尝试让 Agent 自主编排；返回 None 表示放弃，交给澄清流程。

        只在「校验判定多轨道命中」时调用，因此不影响原有的单意图快路径：
        简单请求依旧走 planner → 单轨道 handler，不多花一次 LLM 调用。
        """
        if self.agent is None:
            return None

        query = ""
        if state.pending_turn is not None and state.pending_turn.user_message is not None:
            query = (state.pending_turn.user_message.text or "").strip()
        if not query:
            return None

        # Agent 内部是多轮 LLM + 多次工具调用，本来就比单步慢，阈值放宽到 15 秒
        with stage("agent", slow_ms=15000):
            result = await self.agent.run(query, state)

        if result.ok and result.answer:
            mark(route="agent")
            logger.info(
                "[perf] agent 完成 steps={} tools={}",
                len(result.steps),
                ",".join(result.used_tools) or "none",
            )
            return [BotMessage(text=result.answer)]

        # 失败原因写进 trace，方便统计「Agent 接管成功率」和失败类型分布
        mark(agent_fallback=result.reason or "unknown")
        logger.info(
            "[perf] agent 放弃 reason={} steps={}，回落到澄清",
            result.reason or "unknown",
            len(result.steps),
        )
        return None

    # 处理卡片对象方法
    async def _handle_object_message(self,
                            obj_msg: FocusedObject,
                            state: DialogueState,
                            flow_list: FlowList):

        # # 三个情况
        # # 1、 如果当前没有活跃的用户，说明就是单独的直接点击发送了卡片
        # if state.active_task is None:
        #     # 返回一个错误信息
        #     return await self.clarify_responser.respond(
        #         ClarifyReason.OBJECT_REQUIRES_INTENT,
        #         state,
        #     )
        #
        # # 2、 获取 传入的user_message中对象的类型，order  product
        # user_obj = user_message.object
        #
        # # 如果是order       order_number
        # if user_obj is not None:
        #     if user_obj.type == "order":
        #         # 如果是订单，则判读active_task中需要的槽位是否是order_number，是否有值
        #         active_task = state.active_task
        #
        #         # 如果在里面，则说明该槽位已经有值，则不需要操作卡片对象
        #         if "order_number" not in active_task.slots :
        #             flow = self.task_handler.flows_list.get_flow_by_id(active_task.flow_id)
        #             if "order_number" in flow.slots:
        #                 # 如果发送的卡片数据，在这个流程需要的槽位中
        #                 commands = [SetSlotsCommand("set_slots",{"order_number":user_obj.id})]
        #
        #
        #     elif user_obj.type == "product":
        #         # 如果是商品，则判读active_task中需要的槽位是否是product_id，是否有值

        """
              能够将卡片的对象消息填入到槽位中去---->能够构建SetSlotsCommand
              1. 可以构建SetSlotsCommand(流程缺该槽位，正好点击卡片补充上)---继续推进流程的后续step步骤，（TaskHandler.hand(commands=[command]):1. 解析四种command 2.利用流程推挤器推进系统流程、业务流程）
              2. 不用构建SetSlotsCommand(流程不缺这个槽位，点击卡片)---继续推进流程的当前step步骤（TaskHandler.hand(command=[])）
              3. 不用构建SetSlotsCommand(没有流程，点击卡片) --- 让意图澄清器澄清到底点击这个对象，您想干嘛??
              :param obj_msg:
              :param state:
              :return:
              """

        # 1. 解析对象成为SetSlotsCommand
        command = self._resolve_object_command(
            obj_message=obj_msg,
            state=state,
            flows=flow_list,
        )

        # 2. 判断如果command存在
        if command:
            return await self.task_handler.handle(commands=[command],state=state)
            # return [BotMessage(text="卡片对象可以设置槽位的数值")]

        # 3. command不存在，流程是否存在
        # 3.1 流程如果存在,继续处理流程的当前step
        if state.active_task is not None:
            return await self.task_handler.handle(commands=[],state=state)
            # return [BotMessage(text="卡片对象不需要操作，直接进行下一步")]

        # 3.2 流程如果不存在，意图澄清
        return await self.clarify_responser.respond(reason=ClarifyReason.MISSING_FOCUSED_OBJECT, state=state)


    def _resolve_object_command(self,
                                obj_message: FocusedObject,
                                state: DialogueState,
                                flows:FlowList) -> Command | None:
        """
        卡片类型是订单：SetSlotsCommand(slots={"order_number":obj_message.id})
        卡片类型是商品：SetSlotsCommand(slots={"product_number":obj_message.id})
        :param obj_message:
        :param state:
        :param flows:
        :return:
        """

        # 1. 判断消息的类型

        if obj_message.type == "order":

            if self._try_build_slots_command(state, flows, "order_number"):
                return SetSlotsCommand(command="set_slots", slots={"order_number": obj_message.id})

            return None

        if obj_message.type == "product":
            if self._try_build_slots_command(state, flows, "product_id"):
                return SetSlotsCommand(command="set_slots", slots={"product_id": obj_message.id})
            return None

        return None


    def _try_build_slots_command(self,
                                 state: DialogueState,
                                 flows: FlowList,
                                 slot_name: str) -> bool:

        # 1. 判断当前是否有业务流程
        activated_task = state.active_task
        if activated_task is None:
            return False

        # 2. 判断业务流程Flow(防御性代码:95)
        flow = flows.get_flow_by_id(activated_task.flow_id)
        if flow is None:
            return False

        # 3. 判断槽位是否已经填写过了。(幂等性校验)---防御性代码
        if activated_task.slots.get(slot_name):
            return False

        # 4. 判断你点击的卡片是不是当前step正在收集的槽位 （当前正在收集的槽位是refund_reason，点击了卡片）
        for step in flow.steps:
            if isinstance(step, CollectStep) and step.slot_name == slot_name:
                return True

        return False