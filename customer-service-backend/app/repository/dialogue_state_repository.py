import asyncio
import json
import os
from typing import Final

from sqlalchemy import select
from sqlalchemy.dialects.mysql import insert
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine, async_sessionmaker
from sqlalchemy.orm import sessionmaker

from app.domain.state import DialogueState
from app.models.dialogue_state import DialogueStateRecord

# 数据库地址：优先读环境变量，缺省保留原硬编码值以便本地直接启动
DEFAULT_DSN: Final[str] = "mysql+asyncmy://root:root@192.168.200.10:3306/customer_service?charset=utf8mb4"

# 模块级单例：连接池和会话工厂只在应用启动时创建一次，不再每请求新建 engine
_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker | None = None


def init_repository(dsn: str | None = None, *, pool_size: int = 10, max_overflow: int = 20) -> None:
    """在 FastAPI lifespan 中调用一次，建立全局连接池；重复调用安全。"""
    global _engine, _session_factory
    if _engine is not None:
        return

    actual_dsn = dsn or os.getenv("DATABASE_URL", DEFAULT_DSN)
    # 注意：不能用 pool_pre_ping=True。SQLAlchemy 2.0 + aiomysql 适配层的
    # ping() 签名缺 reconnect 参数，取连接时会抛
    # "AsyncAdapt_aiomysql_connection.ping() missing 1 required positional argument"。
    # 改用 pool_recycle 定期回收空闲连接，同样能防 MySQL 8 小时断连。
    _engine = create_async_engine(
        actual_dsn,
        pool_size=pool_size,
        max_overflow=max_overflow,
        pool_recycle=3600,
    )
    _session_factory = async_sessionmaker(bind=_engine, expire_on_commit=False)


def get_session_factory() -> async_sessionmaker:
    """取单例会话工厂；若调用方尚未初始化，则按默认配置懒初始化。"""
    if _session_factory is None:
        init_repository()
    return _session_factory


async def close_repository() -> None:
    """应用关闭时释放连接池。"""
    global _engine, _session_factory
    if _engine is not None:
        await _engine.dispose()
    _engine = None
    _session_factory = None


# 状态 聚合根 对应的存和取
class DialogueStateRepository:

    def __init__(self,session:AsyncSession):

        self.session = session

    # 存数据
    async def save_state(self,state: DialogueState):
        # 获取sender_id
        sender_id = state.sender_id

        # 获取state的json格式数据
        state_json = json.dumps(state.to_dict(),ensure_ascii=False)

        # 添加语句
        insert_sql = insert(DialogueStateRecord).values(sender_id=sender_id, state_json=state_json)
        # 改为添加或者修改语句
        insert_or_update_sql = insert_sql.on_duplicate_key_update(state_json=state_json)

        await self.session.execute(insert_or_update_sql)

        # 4. commit
        await self.session.commit()

    # 取数据
    async def load_state(self,sender_id:str) -> DialogueState:

        # 根据id查询数据，并转换成对象
        sql = (select(DialogueStateRecord)
                           .where(DialogueStateRecord.sender_id==sender_id))

        result = await self.session.execute(sql)
        record = result.scalar_one_or_none()

        # 判读record 是否有值
        if record:
            # 转换成对象
            return DialogueState.from_dict(json.loads(record.state_json))

        else:
            # 创建一个新的对象
            return DialogueState(sender_id = sender_id)


# if __name__ == '__main__':
#     # 测试案例
#     # session
#
#     engine = create_async_engine("mysql+asyncmy://root:root@192.168.200.10:3306/customer_service?charset=utf8mb4")
#
#     session_factory = async_sessionmaker(bind=engine)
#
#     async def test():
#         async with session_factory() as session:
#             async with session.begin():
#
#                 repository = DialogueStateRepository(session)
#
#                 state = await repository.load_state("1001")
#                 # state = DialogueState(sender_id="1001")
#
#                 print(state)
#
#                 state.current_session_id = "10086"
#
#                 await repository.save_state(state)
#
#         await engine.dispose()
#
#     asyncio.run(test())
