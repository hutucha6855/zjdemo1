from app.domain.state import DialogueState
from app.knowledge.intents import KnowledgeIntent
from app.plan.turn_plan import TurnPlan, TurnPlanValidateResult, ClarifyReason
from app.task.command.commands import StartedFlowCommand, ResumedFlowCommand, CancelFlowCommand, SetSlotsCommand
from app.task.flow.Flows import FlowList


class TurnPlanValidator:

    # 校验 turn_plan对象
    def validate(self,
                 turn_plan: TurnPlan,
                 state: DialogueState,
                 flow_list: FlowList,
                 intents: dict[str, KnowledgeIntent]
                 ) -> TurnPlanValidateResult:
        # 1、 校验TurnPlan 中成员对象的个数，有且仅有一个是咱们需要的

        if turn_plan is None:
            # 没有一个任务
            return TurnPlanValidateResult(valid = False,reason=ClarifyReason.MISSING_TRACK)
        else:
            turns_list = []

            if turn_plan.task is not None:
                turns_list.append("task")
            if turn_plan.knowledge is not None:
                turns_list.append("knowledge")
            if turn_plan.chitchat is not None:
                turns_list.append("chitchat")

            # 判断turns_list 的个数
            if len(turns_list) < 1 :
                # 说明是没有匹配到任何一个流程
                return TurnPlanValidateResult(valid=False, reason=ClarifyReason.MISSING_TRACK)
            elif len(turns_list) > 1:
                # 说明匹配到了多个流程
                return TurnPlanValidateResult(valid=False, reason=ClarifyReason.MULTIPLE_TRACKS)
            else:
                # 刚好能匹配上一个流程

                if turns_list[0] == "task":
                    # 如果是task任务，则进行校验
                    task = turn_plan.task

                    # 1、 是否有commands
                    if task.commands is None or len(task.commands) == 0:
                        return TurnPlanValidateResult(valid=False, reason=ClarifyReason.MISSING_TASK_COMMANDS)

                    # 2、 commands中的内容，是否是指定的4个
                    command_classes = (StartedFlowCommand,ResumedFlowCommand,CancelFlowCommand,SetSlotsCommand)
                    if not all([isinstance(command,command_classes) for command in task.commands ]):
                        # 如果能进来，说明task.commands中有不认识的命令
                        return TurnPlanValidateResult(valid=False, reason=ClarifyReason.INVALID_TASK_COMMANDS)

                    # 3、 最多只能有一个StartedFlowCommand
                    start_commands = [command  for command in task.commands if isinstance(command,StartedFlowCommand)]
                    if len(start_commands) > 1:
                        return TurnPlanValidateResult(valid=False, reason=ClarifyReason.MULTIPLE_TASK_FLOWS)

                    # 4、 StartedFlowCommand中的 flow_id必须是存在的
                    if start_commands is not None and len(start_commands) > 0:
                        flow_id = start_commands[0].flow

                        # 判断是否存在
                        flow = flow_list.get_flow_by_id(flow_id)

                        if flow is None:
                            # 如果这个对象不存在，错误的flow_id
                            return TurnPlanValidateResult(valid=False, reason=ClarifyReason.UNKNOWN_TASK_FLOW)


                elif turns_list[0] == "knowledge":
                    # 如果是knowledge任务，则进行校验

                    # 1、 intents: list[str]的值是空值，则验证失败
                    plan_intents = turn_plan.knowledge.intents

                    if plan_intents is None or len(plan_intents) == 0:
                        return TurnPlanValidateResult(valid=False, reason=ClarifyReason.MISSING_KNOWLEDGE_INTENT)

                    # 2、 需要requires_object="product"，但是state中没有该对象，则验证失败
                    # 先获取KNOWLEDGE_INTENTS中对应的KnowledgeIntent对象，是否有requires_object字段的值
                    # 然后再获取state中focused_object是否有对应的值
                    for intent in plan_intents:
                        requires_object = intents[intent].requires_object

                        if requires_object is not None:
                            # 获取state中focused_object
                            focused_object = state.focused_object

                            if focused_object is None or focused_object.type != requires_object:
                                # 如果state中没有focused_object，或者对象的type类型不一致，则验证失败
                                return TurnPlanValidateResult(valid=False, reason=ClarifyReason.MISSING_FOCUSED_OBJECT)


                # chitchat闲聊任务，无需校验
                return TurnPlanValidateResult(valid=True)



