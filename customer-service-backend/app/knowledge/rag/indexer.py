"""离线索引编排：加载文档 -> 切分 -> 向量化 -> 写入 Qdrant。"""
from __future__ import annotations  # 延迟注解求值，兼容旧版 Python 的类型写法

import hashlib  # 计算内容指纹（content_hash），便于排查重复数据
import time  # 统计建索引耗时

from loguru import logger  # 项目统一的日志库

from app.knowledge.rag.config import get_rag_config  # 读配置
from app.knowledge.rag.embedder import get_embedder  # 向量化单例
from app.knowledge.rag.loader import load_documents  # 文档加载
from app.knowledge.rag.qdrant_store import get_store  # Qdrant 存储单例
from app.knowledge.rag.splitter import split_markdown  # 文档切分


def build_index(rebuild: bool = True) -> dict:  # 离线建索引的主流程
    """构建知识库索引。

    rebuild=True 会先删除同名 collection 再重建，保证重复执行不会产生重复数据。
    """
    cfg = get_rag_config()  # 读取全量配置（目录、collection、维度等）
    started_at = time.perf_counter()  # 记录起始时间，用于统计耗时

    docs = load_documents(cfg.kb_dir, default_kb_id=cfg.kb_id)  # 第 1 步：递归加载全部文档；未声明 kb_id 的文档用 .env 的 RAG_KB_ID 兜底
    if not docs:  # 一个文档都没有
        raise RuntimeError(f"知识库目录里没有找到文档：{cfg.kb_dir}")  # 直接报错，别往下走

    chunks = []  # 所有文档切分后的块统一放这里
    for doc in docs:  # 逐篇文档处理
        doc_chunks = split_markdown(  # 第 2 步：按标题层级切分
            markdown_text=doc.content,  # 文档正文
            doc_id=doc.doc_id,  # 文档标识，写进每块 payload
            source_url=doc.source_url,  # 来源链接，写进每块 payload
            chunk_size=cfg.chunk_size,  # 单块字符上限
            overlap=int(cfg.chunk_overlap),  # 相邻块重叠字符数
            kb_id=doc.kb_id,  # 把文档级 kb_id 透传给每个 chunk，产品与政策由此分库
        )
        chunks.extend(doc_chunks)  # 累加到总块列表
        logger.info("文档 {} (kb_id={}) 切分为 {} 块", doc.doc_id, doc.kb_id, len(doc_chunks))  # 打日志，方便确认切块粒度和分库结果

    if not chunks:  # 切完一块都没有（比如文档全是空行）
        raise RuntimeError("文档切分后没有任何内容块，请检查文档格式")  # 报错终止

    embedder = get_embedder()  # 第 3 步准备：拿向量模型（懒加载，首次会花 10-20 秒）
    store = get_store()  # 拿 Qdrant 客户端

    if embedder.dim != cfg.dim:  # 模型实际输出维度与配置不一致
        raise ValueError(  # 维度不一致写进去检索会全错，提前拦截
            f"模型输出维度 {embedder.dim} 与配置 EMBEDDING_DIM={cfg.dim} 不一致，"
            "请把 .env 里的 EMBEDDING_DIM 改成模型真实维度"
        )

    store.ensure_collection(cfg.collection, embedder.dim, rebuild=rebuild)  # 第 4 步：确保集合就绪（rebuild 先删后建）

    vectors = embedder.encode_documents([chunk.text for chunk in chunks])  # 第 5 步：把所有块文本批量编码成向量

    rows = [  # 第 6 步：把块与向量组装成待写入的行
        {
            "id": f"{chunk.doc_id}-{chunk.chunk_no}",  # 业务主键：文档ID-块序号，入库时会被转成确定性 UUID
            "vector": vector,  # 向量本体
            "text": chunk.text,  # 块文本（含标题前缀），检索命中后拼 prompt 用
            "doc_id": chunk.doc_id,  # 所属文档
            "doc_title": chunk.doc_title,  # 文档标题，展示用
            "section_path": chunk.section_path,  # 章节路径，引用展示用
            "chunk_no": chunk.chunk_no,  # 块序号
            "source_url": chunk.source_url,  # 来源链接
            "kb_id": chunk.kb_id,  # 知识库标识，来自文档 front-matter；检索过滤的核心字段
            "content_hash": hashlib.md5(chunk.text.encode("utf-8")).hexdigest(),  # 内容指纹，用于排查重复/对比变更
        }
        for chunk, vector in zip(chunks, vectors)  # 块与向量按顺序一一配对
    ]

    inserted = store.insert(cfg.collection, rows)  # 第 7 步：批量写入 Qdrant（upsert + wait 落盘）

    return {  # 返回统计信息，cli 会把它打印出来
        "collection": cfg.collection,  # 目标集合名
        "documents": len(docs),  # 文档数
        "chunks": len(chunks),  # 切分出的总块数
        "inserted": inserted,  # 服务端确认写入的条数
        "row_count": store.count(cfg.collection),  # 落盘后的精确总点数（应与 inserted 一致）
        "kb_ids": sorted({chunk.kb_id for chunk in chunks}),  # 本次入库涉及的知识库标识，便于一眼确认产品/政策是否已拆开
        "dim": embedder.dim,  # 实际向量维度
        "elapsed_seconds": round(time.perf_counter() - started_at, 2),  # 全程耗时（秒）
    }
