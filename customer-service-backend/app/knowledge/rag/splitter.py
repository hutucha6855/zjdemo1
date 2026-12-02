"""文档切分：按 Markdown 标题层级切分，并保留标题路径作为上下文。"""
from __future__ import annotations  # 延迟注解求值，兼容旧版 Python 的类型写法

import re  # 正则表达式，用于识别 Markdown 标题行
from dataclasses import dataclass  # 声明纯数据载体类

HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")  # 匹配标题行：1-6 个 # 开头 + 空格 + 标题文字
SENTENCE_END = ("。", "！", "？", "；", "!", "?", ";", "\n")  # 句子结束符集合，超长切块时优先在这些位置断开


@dataclass(slots=True)  # slots=True：属性固定时更快、更省内存
class Chunk:  # 切分后的一个内容块
    text: str            # 实际写入向量库的文本（带标题路径前缀）
    doc_id: str          # 所属文档的唯一标识
    doc_title: str       # 所属文档的标题
    section_path: str    # 该块所在的章节路径，如「三款配置对比 > 对比总表」
    chunk_no: int        # 块序号，同一文档内从 1 递增
    source_url: str      # 所属文档的资料来源链接
    char_count: int      # 正文部分的字符数（不含前缀），用于观察切块粒度
    kb_id: str           # 所属知识库标识，写入 Qdrant payload 供检索过滤，实现产品/政策隔离


def _is_table(text: str) -> bool:  # 判断一段文本是否主要是 Markdown 表格
    lines = [line for line in text.splitlines() if line.strip()]  # 取出所有非空行
    if not lines:  # 没有内容行
        return False  # 不算表格
    table_lines = [line for line in lines if line.lstrip().startswith("|")]  # 以 | 开头的行视为表格行
    return len(table_lines) >= max(3, len(lines) // 2)  # 表格行占比过半（且至少 3 行）才判定为表格


def _split_table(text: str, rows_per_chunk: int = 6) -> list[str]:  # 表格专用切分
    """表格按行切分，每块都带上表头，避免 LLM 看到没有列名的数据。"""
    lines = [line for line in text.splitlines() if line.strip()]  # 取出所有非空行
    if len(lines) <= rows_per_chunk + 2:  # 行数少（表头2行+数据6行以内）时整体保留，不切
        return [text]  # 原样返回单块

    header, body = lines[:2], lines[2:]  # Markdown 表格前两行是「列名行」和「分隔行」，统一当表头；后面全是数据行
    pieces: list[str] = []  # 存放切分结果
    for i in range(0, len(body), rows_per_chunk):  # 数据行按每 6 行一组循环
        pieces.append("\n".join(header + body[i:i + rows_per_chunk]))  # 每块 = 表头 + 6 行数据，保证每块列名完整
    return pieces  # 返回多个表格片段


def _split_long(text: str, chunk_size: int, overlap: int) -> list[str]:  # 普通长文本切分
    """超长文本按句界切分，相邻块保留 overlap 个字符的重叠。"""
    text = text.strip()  # 去掉两端空白
    if not text:  # 空文本没有可切的内容
        return []  # 返回空列表
    if len(text) <= chunk_size:  # 没超过单块上限
        return [text]  # 整块保留
    if _is_table(text):  # 是表格就走表格专用切分（保表头）
        return _split_table(text)  # 表格按行切

    pieces: list[str] = []  # 存放切分结果
    start = 0  # 当前块的起始下标
    total = len(text)  # 文本总长度

    while start < total:  # 滑动窗口，直到覆盖全文
        end = min(start + chunk_size, total)  # 理想终点 = 起点 + 单块上限，但不超过全文长度

        if end < total:  # 只在"这不是最后一块"时才需要找断句点
            # 在句界处断开，避免把一句话切成两半
            cut = max(text.rfind(ch, start, end) for ch in SENTENCE_END)  # 在窗口内找最靠后的句末符号位置
            if cut > start + chunk_size // 2:  # 断句点必须落在窗口后半段，否则块太短，宁可硬切
                end = cut + 1  # 终点挪到句末符号之后（含句号本身）

        piece = text[start:end].strip()  # 截出当前块并去掉首尾空白
        if piece:  # 非空才收录
            pieces.append(piece)  # 加入结果

        if end >= total:  # 已经切到结尾
            break  # 退出循环
        start = max(end - overlap, start + 1)  # 下一块起点 = 本块终点往前回退 overlap 个字符（保证至少前进 1 位，防死循环）

    return pieces  # 返回全部片段


def _parse_sections(markdown_text: str) -> tuple[str, list[tuple[str, str]]]:  # 解析章节结构
    """解析 Markdown，返回 (文档标题, [(章节路径, 正文), ...])。"""
    stack: list[tuple[int, str]] = []  # 标题栈，元素为 (标题级别, 标题文字)，维护当前的标题层级路径
    doc_title = ""  # 一级标题（文档名）
    sections: list[tuple[str, str]] = []  # 解析结果：每个元素是 (章节路径, 该章节的正文)
    buffer: list[str] = []  # 暂存当前章节的正文行

    def flush() -> None:  # 把缓冲区里的正文作为一个章节落盘
        body = "\n".join(buffer).strip()  # 拼接正文行并去空白
        buffer.clear()  # 清空缓冲区，准备装下一个章节
        if not body:  # 空章节（两个标题相邻时会出现）
            return  # 直接跳过
        titles = [title for _, title in stack]  # 从标题栈里取出当前层级的所有标题文字
        # 一级标题是文档名，放进 section_path 会重复，这里去掉
        if len(titles) <= 1:  # 只有零个或一个标题
            section_titles = [] if titles and titles[0] == doc_title else titles  # 唯一标题若就是文档名则置空，避免「标题 > 标题」重复
        else:  # 有多级标题
            section_titles = titles[1:]  # 丢掉第一个（文档名），只保留章节路径
        sections.append((" > ".join(section_titles), body))  # 路径用「 > 」连接，和正文一起存入结果

    for line in markdown_text.splitlines():  # 逐行扫描
        matched = HEADING_RE.match(line)  # 尝试按标题行匹配
        if matched:  # 是标题行
            flush()  # 先把上一个章节的正文落盘
            level = len(matched.group(1))  # 标题级别 = # 的个数
            title = matched.group(2).strip()  # 标题文字
            while stack and stack[-1][0] >= level:  # 把栈里级别不低于当前标题的都弹出（回到正确的父层级）
                stack.pop()  # 逐个弹出
            stack.append((level, title))  # 当前标题入栈，构成新路径
            if level == 1:  # 一级标题
                doc_title = title  # 记为文档名
        else:  # 普通正文行
            buffer.append(line)  # 暂存到当前章节的缓冲区

    flush()  # 文件结束时把最后一个章节落盘
    return doc_title, sections  # 返回文档标题和全部章节


def split_markdown(  # 对外的切分入口，被 indexer 调用
    markdown_text: str,  # 文档正文
    doc_id: str,  # 文档唯一标识
    source_url: str,  # 资料来源链接
    chunk_size: int,  # 单块字符上限
    overlap: int,  # 相邻块重叠字符数
    kb_id: str = "",  # 知识库标识，由 indexer 从文档 front-matter 读出后透传
) -> list[Chunk]:  # 返回切分结果列表
    """把一篇 Markdown 切成若干块，每块带上「文档标题 > 章节路径」前缀。"""
    doc_title, sections = _parse_sections(markdown_text)  # 先解析出章节结构
    chunks: list[Chunk] = []  # 最终的块列表
    index = 0  # 块序号计数器，同一文档内从 1 递增

    for section_path, body in sections:  # 逐个章节处理
        prefix = f"{doc_title} > {section_path}\n" if section_path else f"{doc_title}\n"  # 每块开头的上下文前缀，让向量「带着标题语义」，检索更准
        for piece in _split_long(body, chunk_size, overlap):  # 章节正文若超长则继续细切
            index += 1  # 序号自增
            chunks.append(  # 组装成一个 Chunk
                Chunk(
                    text=prefix + piece,  # 前缀 + 正文，作为向量化与入库的最终文本
                    doc_id=doc_id,  # 记录所属文档
                    doc_title=doc_title,  # 记录文档标题
                    section_path=section_path,  # 记录章节路径
                    chunk_no=index,  # 记录块序号
                    source_url=source_url,  # 记录来源链接
                    char_count=len(piece),  # 记录正文长度，便于观察切块粒度
                    kb_id=kb_id,  # 记录知识库标识，后续写入 payload 用于按意图过滤检索
                )
            )

    return chunks  # 返回全部块
