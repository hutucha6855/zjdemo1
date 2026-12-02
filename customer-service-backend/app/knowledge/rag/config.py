"""RAG 检索相关的配置。

配置项全部来自项目根目录的 .env，未配置时使用下列默认值。
"""
from __future__ import annotations  # 延迟注解求值，兼容旧版 Python 的类型写法

import os  # 读取系统环境变量
from dataclasses import dataclass  # 用 dataclass 简化"纯配置数据类"的定义
from functools import lru_cache  # 缓存装饰器：配置只需读一次，之后复用
from pathlib import Path  # 面向对象的文件路径工具，跨 Windows/Linux 通用

import dotenv  # 读取 .env 配置文件的工具库

# app/knowledge/rag/config.py -> parents[3] 就是项目根目录（rag -> knowledge -> app -> 项目根）
PROJECT_ROOT = Path(__file__).resolve().parents[3]  # 定位项目根目录的绝对路径，避免依赖运行时 cwd

dotenv.load_dotenv(PROJECT_ROOT / ".env")  # 启动时把项目根 .env 的键值对注入环境变量（已存在的变量不覆盖）

# BGE 中文模型官方推荐的查询前缀：文档入库时不加，查询时加
QUERY_INSTRUCTION = "为这个句子生成表示以用于检索相关文章："  # BGE 系列 query 侧指令前缀，能提升检索效果


@dataclass(frozen=True)  # frozen=True 让配置对象不可变，防止运行中被误改
class RagConfig:  # RAG 模块的全量配置载体
    model_path: str          # 本地 BGE 模型目录
    dim: int                 # 向量维度（bge-base-zh-v1.5 是 768）
    device: str              # 向量计算设备：cpu / cuda
    qdrant_url: str          # Qdrant 连接地址（HTTP，默认端口 6333）
    qdrant_token: str | None  # Qdrant API key，未开启鉴权时为空
    collection: str          # Qdrant collection 名（相当于关系库里的"表"）
    kb_id: str               # 知识库标识，写入 payload 用于过滤
    top_k: int               # 默认召回条数
    score_threshold: float   # 相似度阈值，低于该值视为没查到
    chunk_size: int          # 单块字符数
    chunk_overlap: int       # 相邻块重叠字符数
    kb_dir: Path             # 知识库文档目录
    query_instruction: str = QUERY_INSTRUCTION  # 查询前缀，默认取上面的常量


def _resolve_model_path(raw: str) -> str:  # 下划线开头表示模块内部私有函数
    """定位本地 BGE 模型目录。

    查找顺序：配置的绝对路径 -> 项目根下的相对路径 -> 项目根 models/ 下任意 bge* 目录。
    """
    candidates: list[Path] = []  # 待尝试的候选路径列表
    p = Path(raw)  # 把配置字符串转成 Path 对象
    if p.is_absolute():  # 判断是否是绝对路径（如 D:/xxx/models/bge）
        candidates.append(p)  # 绝对路径直接作为候选
    else:  # 相对路径的场景（如 models/bge-base-zh-v1.5）
        candidates.append(PROJECT_ROOT / p)  # 拼到项目根下再作为候选

    for candidate in candidates:  # 逐个候选路径验证
        if (candidate / "config.json").exists():  # config.json 是 HuggingFace 模型目录的标志文件，存在说明模型完整
            return str(candidate)  # 命中即返回字符串形式的路径

    models_dir = PROJECT_ROOT / "models"  # 兜底：项目根下的 models 目录
    if models_dir.is_dir():  # models 目录存在才继续找
        for candidate in sorted(models_dir.glob("bge*")):  # 按名字排序遍历 models/ 下所有 bge 开头的目录
            if (candidate / "config.json").exists():  # 同样用 config.json 确认是完整的模型目录
                return str(candidate)  # 返回第一个找到的模型目录

    raise FileNotFoundError(  # 三层都没找到，抛出带排查提示的异常
        "没有找到 BGE 向量模型，请检查 .env 中的 EMBEDDING_MODEL_PATH。\n"
        f"当前配置：{raw}\n"
        f"已尝试：{[str(c) for c in candidates]}，以及 {models_dir} 下的 bge* 目录。"
    )


def _resolve_kb_dir(raw: str) -> Path:  # 解析知识库文档目录
    p = Path(raw)  # 配置字符串转 Path
    path = p if p.is_absolute() else PROJECT_ROOT / p  # 绝对路径直接用，相对路径拼到项目根下
    if not path.exists():  # 目录必须真实存在，否则建索引时无从读起
        raise FileNotFoundError(f"知识库目录不存在：{path}")  # 给出明确路径的报错
    return path  # 返回解析后的目录路径


@lru_cache(maxsize=1)  # 进程级缓存：无论调多少次都只真正执行一次，配置对象全局共享
def get_rag_config() -> RagConfig:  # 对外的配置获取入口，其他模块统一从这里拿配置
    return RagConfig(  # 组装配置对象
        model_path=_resolve_model_path(os.getenv("EMBEDDING_MODEL_PATH", "models/bge-base-zh-v1.5")),  # 模型目录，找不到会直接报错
        dim=int(os.getenv("EMBEDDING_DIM", "768")),  # 向量维度，必须与模型实际输出一致
        device=os.getenv("EMBEDDING_DEVICE", "cpu"),  # 计算设备，默认 CPU
        qdrant_url=os.getenv("QDRANT_URL", "http://192.168.200.10:6333"),  # Qdrant 服务地址（虚拟机）
        qdrant_token=os.getenv("QDRANT_TOKEN") or None,  # token 为空字符串时归一化为 None（QdrantClient 要求）
        collection=os.getenv("QDRANT_COLLECTION", "lenovo_laptop_kb"),  # 存向量块的 collection 名
        kb_id=os.getenv("RAG_KB_ID", "lenovo_laptop"),  # 知识库标识，检索时按它过滤
        top_k=int(os.getenv("RAG_TOP_K", "6")),  # 每次检索召回的条数
        score_threshold=float(os.getenv("RAG_SCORE_THRESHOLD", "0.35")),  # 相似度门槛，实测相关 0.42+、无关 0.31 以下
        chunk_size=int(os.getenv("RAG_CHUNK_SIZE", "400")),  # 单块最大字符数
        chunk_overlap=int(os.getenv("RAG_CHUNK_OVERLAP", "60")),  # 相邻块重叠字符数，避免语义在边界处被切断
        kb_dir=_resolve_kb_dir(os.getenv("RAG_KB_DIR", "data/knowledge_base")),  # 知识库文档所在目录
    )
