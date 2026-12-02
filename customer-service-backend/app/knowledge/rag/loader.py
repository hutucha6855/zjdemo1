"""知识库文档加载：读取 Markdown，解析 YAML front-matter。"""
from __future__ import annotations  # 延迟注解求值，兼容旧版 Python 的类型写法

from dataclasses import dataclass  # 声明纯数据载体类
from pathlib import Path  # 跨平台的文件路径类型

import yaml  # 解析文档头部的 YAML front-matter（--- 包裹的元数据块）


@dataclass(slots=True)  # slots=True：属性数量固定时更快、更省内存
class LoadedDoc:  # 一篇解析完成的文档的统一载体
    doc_id: str  # 文档唯一标识，来自 front-matter，缺省用文件名
    title: str  # 文档标题，用于展示与溯源
    source_url: str  # 资料来源链接，检索命中后会随 sources 返回给前端
    kb_id: str  # 知识库标识，来自 front-matter，缺省用 indexer 传入的全局 kb_id
    file_path: Path  # 文档在磁盘上的路径，便于日志排查
    content: str  # 去掉 front-matter 后的正文内容


def _parse_front_matter(text: str) -> tuple[dict, str]:  # 拆出元数据和正文
    if not text.startswith("---"):  # 开头不是 --- 说明没有 front-matter
        return {}, text  # 返回空元数据 + 原文

    parts = text.split("---", 2)  # 最多切两刀：['', '元数据', '正文']，防止正文里再出现 --- 被切碎
    if len(parts) < 3:  # 切不出三段说明格式不对（比如只有开头 ---）
        return {}, text  # 视为没有元数据，返回原文

    try:  # YAML 解析可能因格式错误抛异常
        meta = yaml.safe_load(parts[1]) or {}  # safe_load 只解析基础类型，不会执行任意代码；空块归一化为 {}
    except yaml.YAMLError:  # 捕获 YAML 语法错误
        return {}, text  # 解析失败就当作没有元数据，正文照常处理

    if not isinstance(meta, dict):  # 防御：元数据块解析出来不是字典（比如只有一个字符串）
        return {}, text  # 同样视为无效元数据

    return meta, parts[2].lstrip("\n")  # 返回元数据字典 + 去掉开头空行的正文


def load_documents(kb_dir: Path, default_kb_id: str = "default") -> list[LoadedDoc]:  # 对外的文档加载入口
    """递归读取目录下所有 .md / .txt；文件名的 stem 作为默认 doc_id。

    default_kb_id 是文档 front-matter 未声明 kb_id 时的兜底值，由 indexer 传入 .env 的 RAG_KB_ID。
    """
    files = sorted([*kb_dir.rglob("*.md"), *kb_dir.rglob("*.txt")])  # rglob 递归扫描子目录，让 policies/ 这类子目录也能被加载
    docs: list[LoadedDoc] = []  # 存放解析结果的列表

    for file_path in files:  # 逐个文件处理
        raw = file_path.read_text(encoding="utf-8")  # 以 UTF-8 读取全文，避免中文乱码
        meta, content = _parse_front_matter(raw)  # 拆出元数据与正文
        content = content.strip()  # 去掉正文两端的空白
        if not content:  # 空文件（或全是元数据）直接跳过
            continue  # 处理下一个文件

        docs.append(  # 把解析结果装进数据类并加入列表
            LoadedDoc(
                doc_id=str(meta.get("doc_id") or file_path.stem),  # 优先用 front-matter 的 doc_id，缺省用文件名（不含扩展名）
                title=str(meta.get("title") or file_path.stem),  # 标题同理，缺省用文件名
                source_url=str(meta.get("source_url") or ""),  # 来源链接，缺省为空字符串
                kb_id=str(meta.get("kb_id") or default_kb_id),  # 优先用 front-matter 的 kb_id，缺省用全局配置，实现产品/政策分库
                file_path=file_path,  # 记录原始路径
                content=content,  # 记录正文
            )
        )

    return docs  # 返回全部文档
