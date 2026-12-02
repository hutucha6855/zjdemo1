import asyncio
import logging
from contextlib import asynccontextmanager

import uvicorn
from fastapi import FastAPI
from starlette.middleware.cors import CORSMiddleware

from router.chat_router import router
from app.api.router.tts_router import router as tts_router
from app.api.router.ws_router import router as ws_router
from app.repository.dialogue_state_repository import get_session_factory

logger = logging.getLogger(__name__)


async def _warmup_models() -> None:
    """后台预热两个本地模型。

    只加载权重是不够的：实测首次推理/编码各自还有几秒到二十几秒的一次性开销
    （算子初始化、内存池分配），所以这里各跑一次最小推理把它吃掉，
    否则第一个命中该模型的用户就要干等。预热失败不影响服务启动，调用时还有降级兜底。
    """
    # 1. 检索链路：首次 encode 约 5 秒，Qdrant 首次建连也要几秒，跑一次真实检索一起吃掉
    try:
        from app.knowledge.rag.retriever import get_retriever

        await asyncio.to_thread(get_retriever().retrieve, "预热")
        logger.info("检索链路预热完成")
    except Exception as exc:
        logger.warning("检索链路预热失败（不影响启动）：%s", exc)

    # 2. 本地闲聊模型：加载约 25 秒，首次 generate 还有 20 秒级开销
    try:
        from app.infrastructure.local_llm_client import get_local_llm, is_local_llm_enabled

        if not is_local_llm_enabled():
            return

        model = await asyncio.to_thread(get_local_llm)
        await asyncio.to_thread(model.warmup)
        logger.info("本地闲聊模型预热完成")
    except Exception as exc:
        logger.warning("本地闲聊模型预热失败（不影响启动）：%s", exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # 数据库连接池只在启动时建一次，所有请求复用；关闭时统一释放
    from app.repository.dialogue_state_repository import close_repository, init_repository
    from app.infrastructure.redis_client import close_redis, init_redis
    from app.infrastructure.user_lock import is_distributed_lock_enabled

    init_repository()
    app.state.session_factory = get_session_factory()

    # Redis 只在启用分布式锁时初始化；连不上也不阻断启动，user_lock 会自动降级
    if is_distributed_lock_enabled():
        try:
            redis_client = init_redis()
            await redis_client.ping()
            logger.info("Redis 连接正常，分布式锁已启用")
        except Exception as exc:
            logger.warning("Redis 连接失败（将降级为进程内锁）：%s", exc)

    # 放进 app.state 保存引用，防止任务被垃圾回收
    app.state.model_warmup = asyncio.create_task(_warmup_models())
    try:
        yield
    finally:
        await close_repository()
        if is_distributed_lock_enabled():
            await close_redis()


fast_app = FastAPI(description="智能客服系统", lifespan=lifespan)

fast_app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # 或 ["*"]
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 加载路由
fast_app.include_router(router)
fast_app.include_router(tts_router)
fast_app.include_router(ws_router)


if __name__ == '__main__':
    uvicorn.run(fast_app, host="127.0.0.1", port=18082)


# uvcorn main:app --reload   启动命令