"""RAG（检索增强生成）模块。

包含完整的离线入库与在线检索链路：
    loader   读取知识库文档
    splitter 按 Markdown 标题切分
    embedder BGE 向量化
    milvus_store  已移除，当前使用 Qdrant
    qdrant_store  Qdrant 读写
    indexer  离线索引编排
    retriever    在线检索
"""

from app.knowledge.rag.retriever import RagRetriever, RetrievedChunk, get_retriever

__all__ = ["RagRetriever", "RetrievedChunk", "get_retriever"]
