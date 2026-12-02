from app.task.action.builtid.listener import ActionListener
from app.task.action.builtid.response import ActionResponse
from app.task.action.customer.lookup_logistics import LookupLogisticsAction
from app.task.action.customer.lookup_order_status import LookupOrderStatusAction
from app.task.action.customer.recommend_similar_products import RecommendSimilarProductsAction
from app.task.action.register import ActionRegister
from app.task.action.runner import ActionRunner

# 创建一个ActionRunner对象
def build_action_runner() -> ActionRunner:
    # 创建一个注册器
    register = ActionRegister()

    # 加载内置action   listen   response
    register.register(ActionListener())
    register.register(ActionResponse())

    # 加载自定义action  订单状态  物流状态  商品推荐
    register.register(LookupLogisticsAction())
    register.register(LookupOrderStatusAction())
    register.register(RecommendSimilarProductsAction())

    return ActionRunner(register)

