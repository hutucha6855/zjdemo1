import os

import yaml

from app.task.flow.Flows import Flow, FlowList
from app.task.flow.Links import StaticStepLink, ConditionStepLink, ElseStepLink
from app.task.flow.Slots import Slot
from app.task.flow.Steps import Steps,StepType, StartStep, EndStep, ActionStep, CollectStep


class Loader():
    # 提取方法
    @staticmethod
    def get_next(next: str | list):
        next_list = []
        # 如果next中的值是str，说明就是一个普通的固定边
        if isinstance(next, str):
            next_list.append(
                StaticStepLink(target=next)
            )
        else:
            # 如果next中值是list，说明是一个条件边，需要循环遍历
            for next_dict in next:
                # next_dict 字典中，有可能   if then    也有可能是 else
                if "if" in next_dict.keys():
                    next_list.append(
                        ConditionStepLink(
                            target=next_dict["then"],
                            condition=next_dict["if"]
                        )
                    )
                else:
                    next_list.append(
                        ElseStepLink(
                            target=next_dict["else"]
                        )
                    )

        return next_list

    # 传入一个yml格式的文件，对其进行解析，返回一个FlowList
    @staticmethod
    def load(file_path:str):
        with open(file_path,'r',encoding="utf-8") as f:
            file_data = yaml.safe_load(f)

        # 数据格式file_data
        # print(type(file_data))
        slots_dict = file_data.get("slots")

        # 槽位
        slots = []
        if slots_dict is not None:
            for k,v in slots_dict.items():
                slots.append(Slot(id = k,
                    type = v["type"],
                    label = v["label"],
                    description = v["description"]))

            # print(slots)

        # 流程
        flows_dict = file_data.get("flows")
        flows = []
        if flows_dict is not None:
            for k,v in flows_dict.items():
                # print(k,v)

                # 处理步骤
                steps_list = v["steps"]
                # print(steps_list)

                steps = []

                # 收集本流程用到的槽位：从 collect 节点的 slot_name 提取，
                # 再去全局 slots 定义里找到对应的 Slot 对象。
                # 这样 planner 才能把「这个流程该填哪些字段」告诉大模型。
                used_slot_names = []
                for step_dict in steps_list:
                    if step_dict.get("type") == StepType.COLLECT.value and step_dict.get("slot_name"):
                        name = step_dict["slot_name"]
                        if name not in used_slot_names:
                            used_slot_names.append(name)

                flow_slots = [slot for slot in slots if slot.id in used_slot_names]

                for step_dict in steps_list:
                    # 创建Step对象，根据type不同，创建不同的对象
                    step_type = step_dict["type"]

                    if step_type == StepType.START.value:
                        next = step_dict["next"]

                        # 调用方法
                        next_list = Loader.get_next(next)

                        # 创建一个边对象
                        steps.append(
                            StartStep(
                                id="start",
                                type=StepType.START,
                                next = next_list
                            ))
                    elif step_type == StepType.END.value:
                        steps.append(
                            EndStep(
                                id="end",
                                type=StepType.END,
                                next = []
                            ))
                    elif step_type == StepType.ACTION.value:

                        next = step_dict["next"]

                        # 调用方法
                        next_list = Loader.get_next(next)

                        steps.append(
                            ActionStep(
                                id=step_dict["id"],
                                type=StepType.ACTION,
                                next=next_list,
                                action=step_dict["action"],
                                args=step_dict.get("args",{}),
                            ))
                    else:
                        next = step_dict["next"]

                        # 调用方法
                        next_list = Loader.get_next(next)

                        steps.append(
                            CollectStep(
                                id=step_dict["id"],
                                type=StepType.COLLECT,
                                next=next_list,
                                slot_name=step_dict.get("slot_name",None),
                                response=step_dict.get("response",{})
                            ))

                # 将每一个流程创建一个Flow对象，并存入到flows
                # slots 填本流程实际用到的槽位，不再写死空列表
                flows.append(Flow(
                    id = k,
                    name = v["name"],
                    description = v["description"],
                    steps = steps,
                    slots = flow_slots
                ))

        flowlist = FlowList(flows = flows,slots = slots)

        # print(flowlist)

        return flowlist

    @staticmethod
    def load_many_yml(file_path:str):
        """

        :param file_path: 传入的配置文件目录
        :return:
        """

        flows = []
        slots = []

        for file in os.listdir(file_path):
            flowlist = Loader.load(file_path + file)
            flows.extend(flowlist.flows)
            slots.extend(flowlist.slots)

        return FlowList(flows = flows,slots = slots)


if __name__ == '__main__':
    res = Loader.load_many_yml("../../../flow_config/")
    # print(res)

    # 举例说明step的执行步骤
    # similar_flow = None
    # for flow in res.flows:
    #     if flow.id == "similar_product_recommendation":
    #         similar_flow = flow
    #
    # print(similar_flow)
    #
    # steps = similar_flow.steps
    #
    # start_steps = similar_flow.get_start_step()
    # next = start_steps.next
    # print(start_steps.id)
    #
    # while next is not None and len(next) > 0:
    #
    #     target = ""
    #     for link in next:
    #         if isinstance(link,ConditionStepLink):
    #             # 说明是条件边
    #             if eval(link.condition) :
    #                 # 说明是符合这个条件
    #                 target = link.target
    #
    #                 break
    #         else:
    #             target = link.target
    #
    #     print(target)
    #
    #     # 根据id，获取对应的step，以及对应的next
    #     for s in steps:
    #         if s.id == target:
    #             next = s.next

    refund_flow = None

    for flow in res.flows:
        if flow.id == "refund_request":
            refund_flow = flow

    for step in refund_flow.steps:
        if isinstance(step, ActionStep):
            print(step.args)



    # end = EndStep(id="end",type=StepType.END,next = [])
    # print(end)

# next:
#     - if: "context.get('reason') == 'clarification_rejected'"
#     then: clarification_rejected
#     - if: "context.get('reason') == 'not_supported'"
#     then: not_supported
#     - if: "context.get('reason') == 'no_relevant_answer'"
#     then: no_relevant_answer
#     - else: ask_rephrase
#     {
#         "next": [
#             {"if":"context.get('reason') == 'clarification_rejected'", "then":"clarification_rejected" },
#             {},
#             {},
#             {"else":"ask_rephrase"}
#         ]
#     }

