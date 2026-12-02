"""BGE 向量化：文档与查询共用同一个本地模型。"""
from __future__ import annotations  # 延迟注解求值，兼容旧版 Python 的类型写法

import threading  # 线程锁，保证多线程下单例只创建一次

from app.knowledge.rag.config import QUERY_INSTRUCTION, get_rag_config  # 查询前缀常量与配置入口


class BgeEmbedder:  # BGE 嵌入模型的封装
    """封装 sentence-transformers，统一做归一化，配合 Qdrant 的 COSINE 距离。"""

    def __init__(self, model_path: str, device: str = "cpu") -> None:  # 构造时加载模型（耗时约 10-20 秒）
        from sentence_transformers import SentenceTransformer  # 延迟导入：只有真正实例化时才加载重依赖

        self.model = SentenceTransformer(model_path, device=device)  # 从本地目录加载模型，不联网下载
        # sentence-transformers 5.x 把方法改名为 get_embedding_dimension，这里做兼容
        get_dim = getattr(self.model, "get_embedding_dimension", None)  # 优先取新版本的方法名
        self.dim = get_dim() if callable(get_dim) else self.model.get_sentence_embedding_dimension()  # 新旧版本都能拿到输出维度

    def encode_documents(self, texts: list[str]) -> list[list[float]]:  # 文档侧编码（入库用）
        if not texts:  # 空列表直接返回
            return []  # 避免向模型传空数组

        vectors = self.model.encode(  # 批量编码
            texts,
            batch_size=16,  # 每批 16 条，平衡 CPU 内存占用与速度
            normalize_embeddings=True,  # 归一化到单位长度，配合 COSINE 距离使用
            show_progress_bar=False,  # 关闭进度条（服务端日志不需要）
            convert_to_numpy=True,  # 转成 numpy 数组，便于后面 tolist
        )
        return vectors.tolist()  # numpy 数组转成原生嵌套列表，方便 JSON/客户端序列化

    def encode_query(self, text: str) -> list[float]:  # 查询侧编码（检索用）
        # BGE 系列要求在查询侧加指令前缀，文档侧不加，这样检索效果最好
        return self.encode_documents([QUERY_INSTRUCTION + text])[0]  # 复用文档编码，只是文本前拼上官方指令前缀


_embedder: BgeEmbedder | None = None  # 模块级单例的持有变量
_lock = threading.Lock()  # 双重检查锁，防止并发初始化


def get_embedder() -> BgeEmbedder:  # 对外的单例获取入口
    """懒加载单例：第一次用到时才把模型读进内存。"""
    global _embedder  # 声明修改的是模块级变量
    if _embedder is None:  # 第一次快速判断（无锁）
        with _lock:  # 加锁后再判一次，防止两个线程同时初始化
            if _embedder is None:  # 双重检查：拿到锁后确认仍是 None
                cfg = get_rag_config()  # 读配置（模型路径、设备）
                _embedder = BgeEmbedder(cfg.model_path, cfg.device)  # 真正加载模型，只发生一次
    return _embedder  # 返回全局唯一的实例
