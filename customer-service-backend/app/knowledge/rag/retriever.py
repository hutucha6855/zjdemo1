"""在线检索：查询向量化 -> Milvus 相似度检索 -> 阈值过滤。"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass

from loguru import logger

from app.knowledge.rag.config import get_rag_config
from app.knowledge.rag.embedder import get_embedder
from app.knowledge.rag.qdrant_store import get_store


@dataclass(slots=True)
class RetrievedChunk:
    text: str
    doc_id: str
    doc_title: str
    section_path: str
    source_url: str
    score: float

    def to_source(self) -> dict:
        return {
            "doc_id": self.doc_id,
            "doc_title": self.doc_title,
            "section_path": self.section_path or self.doc_title,
            "source_url": self.source_url,
            "score": round(self.score, 4),
        }


class RagRetriever:
    """供对话引擎调用的检索器。

    内部是同步实现（sentence-transformers 与 qdrant-client 都是同步阻塞的），
    对外提供 aretrieve，用线程池避免阻塞 FastAPI 的事件循环。
    """

    def retrieve(
        self,
        query: str,
        kb_id: str | None = None,
        top_k: int | None = None,
        score_threshold: float | None = None,
    ) -> list[RetrievedChunk]:
        cfg = get_rag_config()
        query = (query or "").strip()
        if not query:
            return []

        limit = top_k or cfg.top_k
        threshold = cfg.score_threshold if score_threshold is None else score_threshold
        kb = kb_id or cfg.kb_id

        try:
            store = get_store()
            if not store.has_collection(cfg.collection):
                logger.warning("Milvus collection {} 不存在，请先执行索引构建", cfg.collection)
                return []

            vector = get_embedder().encode_query(query)
            hits = store.search(
                collection=cfg.collection,
                vector=vector,
                limit=limit,
                kb_id=kb,
            )
        except Exception as exc:
            # 检索属于增强能力，失败时降级为空结果，不能影响整条对话链路
            logger.exception("向量检索失败，已降级为空结果：{}", exc)
            return []

        results: list[RetrievedChunk] = []
        for hit in hits:
            score = float(hit.get("distance", 0.0))
            if score < threshold:
                continue
            entity = hit.get("entity") or {}
            results.append(
                RetrievedChunk(
                    text=str(entity.get("text", "")),
                    doc_id=str(entity.get("doc_id", "")),
                    doc_title=str(entity.get("doc_title", "")),
                    section_path=str(entity.get("section_path", "")),
                    source_url=str(entity.get("source_url", "")),
                    score=score,
                )
            )

        logger.info(
            "RAG 检索完成 query={!r} 召回={} 命中阈值={} 最高分={}",
            query,
            len(hits),
            len(results),
            round(results[0].score, 4) if results else None,
        )
        return results

    async def aretrieve(
        self,
        query: str,
        kb_id: str | None = None,
        top_k: int | None = None,
        score_threshold: float | None = None,
    ) -> list[RetrievedChunk]:
        return await asyncio.to_thread(
            self.retrieve,
            query,
            kb_id,
            top_k,
            score_threshold,
        )


_retriever: RagRetriever | None = None


def get_retriever() -> RagRetriever:
    global _retriever
    if _retriever is None:
        _retriever = RagRetriever()
    return _retriever
