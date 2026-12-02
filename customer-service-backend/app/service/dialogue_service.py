# service 业务处理层
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.domain.messages import UserMessage, ProcessResult
from app.engine.dialogue_engine import DialogueEngine
from app.infrastructure.perf import get_trace, log_summary, stage, start_trace
from app.infrastructure.user_lock import get_user_lock
from app.repository.dialogue_state_repository import DialogueStateRepository, get_session_factory


class DialogueService:

    def __init__(self,
                 engine: DialogueEngine,
                 session_factory: async_sessionmaker | None = None):

        self.engine = engine
        # 默认为模块级单例工厂；不再每请求新建 engine，避免连接池被打满
        self.session_factory = session_factory or get_session_factory()

    async def process_message(self, user_message: UserMessage) -> ProcessResult:

        # 锁必须覆盖 load -> engine -> save 整段。
        # 只锁 save 无效：两个请求会先各自 load 到同一份旧 state，
        # 再依次写回，后写的仍然覆盖先写的。
        # 只有让第二个请求在拿锁时等待，它开始 load 时才能看到第一个请求写回的新 state。
        async with await get_user_lock(user_message.sender_id):
            return await self._process_locked(user_message)

    async def _process_locked(self, user_message: UserMessage) -> ProcessResult:

        # 正常情况下 trace 已经在接口层开好了；这里兜底，保证单独调用 service 也有日志
        if get_trace() is None:
            start_trace(user_message.sender_id)

        # 每个请求从单例工厂取一个 session，用完由 async with 关闭，避免连接泄漏
        async with self.session_factory() as session:
            repository = DialogueStateRepository(session)

            # 获取状态 聚合根（一次 MySQL 查询 + 整个状态 JSON 的反序列化）
            with stage("load_state"):
                state = await repository.load_state(user_message.sender_id)

            # 调用 Engine方法，传入 状态、user_message，返回ProcessResult
            # 内部还会细分成 planner / task / knowledge / chitchat，各段都记到同一个 trace 上
            with stage("engine"):
                process_result = await self.engine.process_message(state, user_message)

            # 将状态聚合根保存（整个状态 JSON 的 upsert，会随会话轮次增长而变慢）
            with stage("save_state"):
                await repository.save_state(state)

        # 请求结束时打一行汇总：总耗时 + 各阶段耗时 + 路由/命中数
        log_summary()

        return process_result
