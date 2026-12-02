from app.domain.messages import BotMessage
from app.domain.state import DialogueState
from app.task.action.builder import build_action_runner
from app.task.command.commands import Command
from app.task.command.processor import CommandProcessor
from app.task.flow.Flows import FlowList
from app.task.flow.executor import FlowExecutor


class TaskHandler:

    def __init__(
            self,
            command_processor: CommandProcessor,
            flows_list:FlowList,
            flow_executor:FlowExecutor,
            ):

        self.flows_list = flows_list
        self.command_processor = command_processor
        self.flow_executor = flow_executor

    # 处理任务
    async def handle(self,
               commands:list[Command],
               state:DialogueState
               ) -> list[BotMessage]:

        # 修改state中的状态数据
        self.command_processor.run(commands,state,self.flows_list)

        print("开始执行flow_executor.execute_flow")
        # 真正执行流程
        li:list[BotMessage] = await self.flow_executor.execute_flow(state,self.flows_list,build_action_runner())

        print("flow_executor.execute_flow流程处理后的结果为:",li)

        return li


