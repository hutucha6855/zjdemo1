from dataclasses import dataclass, field


@dataclass
class KnowledgeIntent:
    id: str
    description: str
    provider_ids: list[str] = field(default_factory=list)
    requires_object: str | None = None
    # RAG 检索时使用的知识库标识，对应 Milvus 里的 kb_id 字段
    knowledge_base_ids: list[str] = field(default_factory=list)


KNOWLEDGE_INTENTS: dict[str, KnowledgeIntent] = {
    "product_info": KnowledgeIntent(
        id="product_info",
        description="查询用户已选中或已提供商品ID的某个具体商品的详情，需要商品卡片或商品ID，不用于泛泛的机型咨询",
        provider_ids=["api.product"], requires_object="product",
    ),
    "order_info": KnowledgeIntent(
        id="order_info",
        description="查询用户已选中或已提供订单号的某个具体订单的详情，需要订单卡片或订单号",
        provider_ids=["api.order"], requires_object="order",
    ),
    "laptop_product_info": KnowledgeIntent(
        id="laptop_product_info",
        description="咨询联想笔记本电脑的型号、配置、屏幕、价格、电池、适用人群、机型对比与选购建议，不需要商品ID",
        provider_ids=["rag.laptop"],
        knowledge_base_ids=["lenovo_laptop"],
    ),
    "refund_policy": KnowledgeIntent(
        id="refund_policy", description="退款政策咨询，如退款条件、退款时效、哪些情况不能退款",
        provider_ids=["faq.default", "rag.default"],
        knowledge_base_ids=["policy_refund"],  # 政策与产品分库，避免检索到笔记本参数
    ),
    "return_policy": KnowledgeIntent(
        id="return_policy", description="退货政策咨询，如退货期限、商品状态要求、退货运费谁承担",
        provider_ids=["faq.default", "rag.default"],
        knowledge_base_ids=["policy_return"],  # 与退款政策分开，避免两者语义互相污染
    ),
    "shipping_policy": KnowledgeIntent(
        id="shipping_policy", description="配送政策咨询，如发货时效、运费规则、配送范围；不用于查询某个具体订单的物流轨迹",
        provider_ids=["faq.default", "rag.default"],
        knowledge_base_ids=["policy_shipping"],  # 具体订单轨迹走任务流 order_status_query，不走这里
    ),
    "platform_rule": KnowledgeIntent(
        id="platform_rule", description="平台规则咨询，如账号隔离、信息安全、价格活动、人工客服转接",
        provider_ids=["rag.default"],
        knowledge_base_ids=["policy_platform"],
    ),
    "general_ecommerce_info": KnowledgeIntent(
        id="general_ecommerce_info", description="电商通用信息咨询，如平台服务时间、账号与信息安全规则",
        provider_ids=["faq.default", "rag.default"],
        knowledge_base_ids=["policy_platform"],  # 通用信息最接近平台规则，不再误召回产品参数
    ),
}
