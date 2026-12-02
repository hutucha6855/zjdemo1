from app.domain.contexts import CanceledSystemContext, TaskContext, InterruptedSystemContext, StartedSystemContext, \
    ResumedSystemContext
from app.domain.state import DialogueState
from app.task.command.commands import Command, StartedFlowCommand, ResumedFlowCommand, CancelFlowCommand, \
    SetSlotsCommand
from app.task.flow.Flows import FlowList


# 常见错误字段名 -> 正确槽位名的兜底映射。
# planner 提示词已经要求模型用合法槽位名，这里再兜一层，
# 防止偶发写错时 collect 节点取不到值、反复追问用户。
SLOT_ALIASES: dict[str, str] = {
    "order_id": "order_number",
    "order_no": "order_number",
    "orderid": "order_number",
    "ordersn": "order_number",
    "订单号": "order_number",
    "waybill_no": "tracking_number",
    "物流单号": "tracking_number",
    "reason": "refund_reason",
    "退款原因": "refund_reason",
    "product": "product_id",
    "商品id": "product_id",
}


class CommandProcessor:

    # 当前的方式，主要用于处理state中的数据
    def run(self,
            commands:list[Command],
            state:DialogueState,
            flows_list:FlowList):
        # 循环遍历commands，获取里面每一个command的具体类型
        # start setslots  canal  resume
        # 根据不同的类型，调用不同的方法

        for command in commands:
            if isinstance(command,StartedFlowCommand):
                self._handle_start_flow(command,state,flows_list)

            elif isinstance(command,ResumedFlowCommand):
                self._handle_resumed_flow(command,state,flows_list)

            elif isinstance(command,CancelFlowCommand):
                self._handle_cancel_flow(command,state,flows_list)

            elif isinstance(command,SetSlotsCommand):
                self._handle_set_slots(command,state,flows_list)

        print("处理state以后的值：",state)


    # 设置槽位的方法
    def _handle_set_slots(self,
                          command:SetSlotsCommand,
                          state:DialogueState,
                          flows_list:FlowList):
        # 拿到当前活跃流程允许使用的槽位名集合
        valid_slot_names = set()
        if state.active_task is not None:
            flow = flows_list.get_flow_by_id(state.active_task.flow_id)
            if flow is not None:
                valid_slot_names = {slot.id for slot in flow.slots}

        # 对模型写出的字段名做归一：合法名直接用，别名映射到合法名，
        # 其余未在流程中定义的字段丢弃，避免污染 state。
        normalized = {}
        for raw_name, value in command.slots.items():
            name = raw_name
            if valid_slot_names and name not in valid_slot_names:
                name = SLOT_ALIASES.get(name, name)
            if valid_slot_names and name not in valid_slot_names:
                print(f"[warn] 丢弃未定义槽位 {raw_name}（流程允许的槽位：{valid_slot_names}）")
                continue
            normalized[name] = value

        state.set_slots(normalized)

    # 取消当前活跃的task任务
    def _handle_cancel_flow(self, command:CancelFlowCommand, state:DialogueState, flows_list:FlowList):

        # 需要展示一个过场，所有的过场，都是system的任务

        # 获取当前正在活跃的task任务的信息 id name
        active_task = state.active_task

        if active_task is not None:
            # 根据业务流程id，获取业务流程对象
            task_flow = flows_list.get_flow_by_id(active_task.flow_id)
            system_flow = flows_list.get_flow_by_id("system_task_canceled")

            # 让当前的活跃的task任务为None
            state.end_activating_task()

            # 启动一个 取消任务的过场任务
            state.start_active_system_task(
                CanceledSystemContext(
                    flow_id="system_task_canceled",
                    step_id=system_flow.get_start_step().id,
                    canceled_flow_id=task_flow.id,
                    canceled_flow_name=task_flow.name,
                )
            )

    # 开启新的任务
    def _handle_start_flow(self, command:StartedFlowCommand, state:DialogueState, flows_list:FlowList):

        # 判断要开启的新任务是否合规
        # 清楚当前系统任务
        state.end_activating_system_task()

        if command.flow.startswith("system_"):
            # 说明开启的是系统任务，是有问题的
            raise ValueError("当前开启的新任务是system任务，本应该开启task任务:",command.flow)

        # 根据command中的flow id值，获取对应的flow对象
        flow = flows_list.get_flow_by_id(command.flow)

        if flow is None:
            # 说明在流程任务列表中，没有找到对应的任务，也就是任务有问题
            raise ValueError("未识别的task任务:", command.flow)

        if flow.get_start_step() is None:
            # 说明该任务中，没有start步骤
            raise ValueError("task任务中没有start步骤:", command.flow)

        # 获取当前活跃的task任务对象
        active_task = state.active_task
        if active_task is not None:
        # 如果当前有活跃的任务
            # 如果当前活跃的任务，跟要开启的新任务，是同一个，则不作操作
            if active_task.flow_id != command.flow:
                # 要被中断的流程任务
                interrupted_flow = flows_list.get_flow_by_id(active_task.flow_id)

                # 中断当前任务
                state.interrupted_activating_task()

                # 查询暂存区，是否有对应的任务，如果有，直接恢复，如果没有则创建新的
                resume_task = state.resumed_interrupted_business_task(command.flow)
                # 如果中断暂存区中，有对应的任务，直接将任务恢复， 并且把当前活跃任务放到暂存区中

                if resume_task:
                    # 启动system恢复流程
                    state.start_active_system_task(
                        ResumedSystemContext(
                            flow_id="system_task_resumed",
                            step_id=flows_list.get_flow_by_id("system_task_resumed").get_start_step().id,
                            resumed_flow_id=flow.id,
                            resumed_flow_name=flow.name
                        )
                    )
                else:
                    # 如果中断暂存区中，也没有对应的任务，  开启新的任务，并且把当前活跃任务放到暂存区中
                    state.start_active_business_task(
                        TaskContext(
                            flow_id=command.flow,
                            step_id=flow.get_start_step().id,
                        )
                    )
                    # 开启打断流程
                    state.start_active_system_task(
                        InterruptedSystemContext(
                            flow_id = "system_task_interrupted",
                            step_id = flows_list.get_flow_by_id("system_task_interrupted").get_start_step().id,
                            interrupted_flow_id = interrupted_flow.id,  # 中断的业务流程ID
                            interrupted_flow_name = interrupted_flow.name,  # 中断的业务流程名字
                            started_flow_id = flow.id,
                            started_flow_name = flow.name
                        )
                    )

        else:
        # 如果当前没有活跃的任务

            # 如果中断暂存区中，有对应的任务，直接将任务恢复
            resume_task = state.resumed_interrupted_business_task(command.flow)

            if resume_task:
                # 启动system恢复流程
                state.start_active_system_task(
                    ResumedSystemContext(
                        flow_id="system_task_resumed",
                        step_id=flows_list.get_flow_by_id("system_task_resumed").get_start_step().id,
                        resumed_flow_id = flow.id,
                        resumed_flow_name = flow.name
                    )
                )

            else:
                # 如果中断暂存区中，也没有对应的任务，  开启新的任务
                state.start_active_business_task(
                    TaskContext(
                        flow_id=command.flow,
                        step_id=flow.get_start_step().id,
                    )
                )

                # 启动  start系统流程
                state.start_active_system_task(
                    StartedSystemContext(
                        flow_id="system_task_started",
                        step_id=flows_list.get_flow_by_id("system_task_started").get_start_step().id,
                        started_flow_id=flow.id,
                        started_flow_name=flow.name
                    )
                )

    # 恢复任务的方法
    # 如果当前有active_task
    #       判断要恢复的有没有指定的id
    #          如果没有指定ID
    #              查找 暂存区中是否有数据，如果有则恢复最后一个，如果没有则不操作
    #          如果指定了ID
    #              判断指定的是否和active_task一致，如果一致，直接返回不处理
    #              如果不一致，则查找 暂存区中是否有数据，如果有则恢复， 如果没有，则新建。 需要将原来的任务进行打断
    # 如果当前没有active_task
    #       判断要恢复的有没有指定的id
    #          如果没有指定ID
    #              查找 暂存区中是否有数据，如果有则恢复最后一个，如果没有则不操作
    #          如果指定了ID
    #              查找 暂存区中是否有数据，如果有则恢复， 如果没有，则新建。 需要将原来的任务进行打断

    def _handle_resumed_flow(self, command:ResumedFlowCommand, state:DialogueState, flows_list:FlowList):

        # 先判断是否有flow_id
        if command.flow is None:
            # 没有值，查询暂存区中是否有数据，如果有则获取最后一个
            if len(state.interrupted_active_tasks) > 0:
                # 获取要恢复的任务
                resumed_task = state.interrupted_active_tasks[-1]
                # 暂存区中，删除该任务
                del state.interrupted_active_tasks[-1]

            else:
                # 没有指定流程id，暂存区中也没有值
                return
        else:
            # 如果有值
            flow = flows_list.get_flow_by_id(command.flow)

            if flow is None:
                # 说明是错误的流程
                return

            # 判断要恢复的任务，是否和当前活跃任务一致，如果一致，则不操作
            if state.active_task is not None and state.active_task.flow_id == command.flow:
                return

            resumed_task = None
            # 没有值，查询暂存区中是否有数据，如果有则获取最后一个
            for i in range(len(state.interrupted_active_tasks)):
                if state.interrupted_active_tasks[i].flow_id == flow.id:
                    # 获取要恢复的值
                    resumed_task = state.interrupted_active_tasks[i]

            if resumed_task is not None:
                # 删除暂存区的值
                state.interrupted_active_tasks.remove(resumed_task)
            else:
                # 暂存区中没有值，创建一个新的值
                resumed_task = TaskContext(
                    flow_id=command.flow,
                    step_id=flow.get_start_step().id,
                )


        # 如果有flow_id的时候，再判断是否有active_task

        if state.active_task is not None:
            # 如果有值，则启动打断流程

            interrupted_flow_id = state.active_task.flow_id
            interrupted_flow_name = flows_list.get_flow_by_id(interrupted_flow_id).name
            # 调用打断方法
            state.interrupted_activating_task()

            # 设置当前活跃的任务为
            state.active_task = resumed_task

            # 启动打断的系统流程
            state.start_active_system_task(
                InterruptedSystemContext(
                    flow_id="system_task_interrupted",
                    step_id=flows_list.get_flow_by_id("system_task_interrupted").get_start_step().id,
                    interrupted_flow_id = interrupted_flow_id,
                    interrupted_flow_name = interrupted_flow_name,
                    started_flow_id = resumed_task.flow_id,
                    started_flow_name= flows_list.get_flow_by_id(resumed_task.flow_id).name
                )
            )

        else:
            # 如果没有值，则启动 恢复流程
            # 设置当前活跃的任务为
            state.active_task = resumed_task

            state.start_active_system_task(
                ResumedSystemContext(
                    flow_id="system_task_resumed",
                    step_id=flows_list.get_flow_by_id("system_task_resumed").get_start_step().id,
                    resumed_flow_id=resumed_task.flow_id,
                    resumed_flow_name=flows_list.get_flow_by_id(resumed_task.flow_id).name
                )
            )





