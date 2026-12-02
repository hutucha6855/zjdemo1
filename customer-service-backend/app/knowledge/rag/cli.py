"""命令行入口。

用法：
    python -m app.knowledge.rag.cli index              全量重建索引
    python -m app.knowledge.rag.cli search "有哪些配置"  检索测试
"""
from __future__ import annotations

import argparse
import asyncio
import sys

from app.knowledge.rag.indexer import build_index
from app.knowledge.rag.retriever import RagRetriever


def _cmd_index() -> None:
    stats = build_index(rebuild=True)
    print("索引构建完成：")
    for key, value in stats.items():
        print(f"  {key}: {value}")


def _cmd_search(query: str, top_k: int | None, kb_id: str | None) -> None:
    chunks = asyncio.run(RagRetriever().aretrieve(query, top_k=top_k, kb_id=kb_id))
    if not chunks:
        print(f"没有检索到高于阈值的结果（kb_id={kb_id or '默认'}）")
        return

    print(f"查询：{query}　知识库：{kb_id or '默认'}\n召回 {len(chunks)} 条：")
    for i, chunk in enumerate(chunks, 1):
        print(f"\n[{i}] score={chunk.score:.4f}  {chunk.doc_title} > {chunk.section_path}")
        print(f"    {chunk.text[:160].replace(chr(10), ' ')}")


def main() -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")

    parser = argparse.ArgumentParser(description="商品知识库 RAG 索引与检索工具")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("index", help="全量重建向量索引")

    search_parser = subparsers.add_parser("search", help="检索测试")
    search_parser.add_argument("query", help="查询文本")
    search_parser.add_argument("-k", "--top-k", type=int, default=None, help="召回条数")
    search_parser.add_argument("--kb-id", type=str, default=None,
                               help="指定知识库标识，如 lenovo_laptop / policy_refund / policy_return / policy_shipping / policy_platform")

    args = parser.parse_args()

    if args.command == "index":
        _cmd_index()
    elif args.command == "search":
        _cmd_search(args.query, args.top_k, args.kb_id)


if __name__ == "__main__":
    main()
