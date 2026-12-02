"""Qdrant 读写封装：建表、写入、向量检索。

对外接口与原 milvus_store 一致：
    ensure_collection(collection, dim, rebuild)
    insert(collection, rows) -> int
    count(collection) -> int
    search(collection, vector, limit, kb_id) -> list[{"distance", "entity"}]

注意：Qdrant 的点 ID 只支持正整数或 UUID，不支持任意字符串，
这里用 uuid5 由「doc_id#chunk_no」生成确定性 UUID，保证重建索引时 ID 稳定。
"""
from __future__ import annotations  # 延迟注解求值，兼容旧版 Python 的类型写法

import threading  # 线程锁，保证多线程下单例只创建一次
import uuid  # 生成确定性 UUID 作为 Qdrant 点 ID
from typing import Any  # 宽泛的字典值类型标注

from app.knowledge.rag.config import get_rag_config  # 配置入口（Qdrant 地址、token）

OUTPUT_FIELDS = [  # 检索命中时需要随向量一起取回的 payload 字段清单
    "text",          # 块正文（带标题路径前缀），拼 prompt 用
    "doc_id",        # 所属文档 ID，溯源用
    "doc_title",     # 所属文档标题，前端展示用
    "section_path",  # 章节路径，展示与引用用
    "chunk_no",      # 块序号
    "source_url",    # 资料来源链接
    "kb_id",         # 知识库标识，检索过滤用
]


def _point_id(row_id: str) -> str:  # 字符串主键转 Qdrant 合法 ID
    """把形如 lenovo_laptop-3 的字符串 ID 转成 Qdrant 要求的确定性 UUID。"""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"rag-chunk:{row_id}"))  # uuid5 按"命名空间+内容"散列，同一个块每次算出的 UUID 都相同


class QdrantStore:  # Qdrant 客户端封装，所有向量库操作都收敛在这里
    """Qdrant 客户端封装，接口与 Milvus 版保持一致，上层代码无需感知差异。"""

    def __init__(self, url: str, token: str | None = None, timeout: int = 10) -> None:  # 构造时建立客户端
        from qdrant_client import QdrantClient  # 延迟导入重依赖，import 本模块不会拖慢服务启动

        self.client = QdrantClient(url=url, api_key=token, timeout=timeout)  # 创建 HTTP 客户端，10 秒超时防虚拟机失联时卡死

    def has_collection(self, collection: str) -> bool:  # 判断集合是否存在
        return self.client.collection_exists(collection_name=collection)  # 直接问服务端

    def drop_collection(self, collection: str) -> None:  # 删除集合
        if self.has_collection(collection):  # 不存在时删除会报错，先判一下
            self.client.delete_collection(collection_name=collection)  # 连同数据、索引一起删除

    def create_collection(self, collection: str, dim: int) -> None:  # 新建集合并定义结构
        from qdrant_client import models  # qdrant_client 的数据模型（VectorParams 等）

        self.client.create_collection(  # 建集合，相当于关系库的建表
            collection_name=collection,  # 集合名
            vectors_config=models.VectorParams(  # 向量字段定义
                size=dim,  # 向量维度，必须与 embedding 模型输出一致（bge-base 是 768）
                distance=models.Distance.COSINE,  # 相似度度量用余弦距离，与 embedder 的归一化配套
            ),
        )
        # 文档块数不大，这些标量字段建索引用于 kb_id 过滤加速
        self.client.create_payload_index(  # 给 payload 字段建标量索引
            collection_name=collection,  # 目标集合
            field_name="kb_id",  # 要索引的字段：检索时按知识库过滤，有索引才不会全表扫
            field_schema=models.PayloadSchemaType.KEYWORD,  # kb_id 是精确匹配值，用 KEYWORD 类型
        )

    def ensure_collection(self, collection: str, dim: int, rebuild: bool) -> None:  # 对外的"确保集合就绪"
        if rebuild:  # 全量重建模式（cli index 默认走这里）
            self.drop_collection(collection)  # 先删旧的，保证没有历史脏数据
        if not self.has_collection(collection):  # 集合不存在
            self.create_collection(collection, dim)  # 就按当前维度新建

    def insert(self, collection: str, rows: list[dict[str, Any]]) -> int:  # 批量写入
        from qdrant_client import models  # 数据模型（PointStruct）

        if not rows:  # 空数据直接返回
            return 0  # 写入 0 条

        points = []  # 组装好的点列表
        for row in rows:  # 每行是一个 chunk 的完整数据
            payload = {key: value for key, value in row.items() if key not in ("id", "vector")}  # 除 id/vector 外的字段全部放进 payload（Qdrant 把业务字段存 payload）
            points.append(  # 构造一个点
                models.PointStruct(
                    id=_point_id(str(row["id"])),  # 字符串主键转成确定性 UUID（Qdrant 不收任意字符串）
                    vector=row["vector"],  # 768 维向量本体
                    payload=payload,  # text、doc_id 等业务字段
                )
            )

        # wait=True：写入即落盘，返回后立刻可检索、可统计
        result = self.client.upsert(collection_name=collection, points=points, wait=True)  # upsert：存在则更新、不存在则插入，天然幂等
        return len(result.operations) if getattr(result, "operations", None) else len(points)  # 优先用服务端回执的写入数，取不到就用本地点数兜底

    def count(self, collection: str) -> int:  # 精确统计点数
        if not self.has_collection(collection):  # 集合不存在
            return 0  # 点数就是 0，避免抛异常
        return self.client.count(collection_name=collection, exact=True).count  # exact=True 精确计数（数据量小，无所谓性能）

    def search(  # 向量相似度检索
        self,
        collection: str,  # 目标集合
        vector: list[float],  # 查询向量（query 经 BGE 编码后）
        limit: int,  # 召回条数
        kb_id: str = "",  # 知识库过滤条件，空串表示不过滤
    ) -> list[dict[str, Any]]:  # 返回统一结构，屏蔽 Qdrant 与 Milvus 的返回差异
        from qdrant_client import models  # 过滤条件的数据模型

        query_filter = None  # 过滤条件默认为空
        if kb_id:  # 指定了知识库
            query_filter = models.Filter(  # 构造 must 条件：kb_id 必须等于指定值
                must=[models.FieldCondition(key="kb_id", match=models.MatchValue(value=kb_id))]
            )

        response = self.client.query_points(  # 1.10+ 推荐的检索 API（旧 search 已标记弃用）
            collection_name=collection,  # 检索的集合
            query=vector,  # 查询向量
            limit=limit,  # 最多返回几条
            query_filter=query_filter,  # kb_id 过滤
            with_payload=True,  # 把 payload 一并取回，省得再查一次
        )

        return [  # 把 Qdrant 的 ScoredPoint 归一化成 {"distance": 分数, "entity": 业务字段}，上层 retriever 不用改
            {"distance": point.score, "entity": dict(point.payload or {})}  # score 即余弦相似度，payload 可能缺省，用空 dict 兜底
            for point in response.points  # 遍历每个命中点
        ]


_store: QdrantStore | None = None  # 模块级单例持有变量
_lock = threading.Lock()  # 双重检查锁


def get_store() -> QdrantStore:  # 对外的单例获取入口
    global _store  # 声明修改模块级变量
    if _store is None:  # 第一次快速判断（无锁）
        with _lock:  # 加锁
            if _store is None:  # 双重检查，防止并发重复建连
                cfg = get_rag_config()  # 读配置里的 Qdrant 地址和 token
                _store = QdrantStore(cfg.qdrant_url, cfg.qdrant_token)  # 只建一次连接客户端
    return _store  # 返回全局唯一实例
