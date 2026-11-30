"""SQLAlchemy 异步引擎与会话。"""

from sqlalchemy.ext.asyncio import (
    AsyncSession,
    AsyncEngine,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.engine import make_url

from app.config import settings


def _build_engine() -> AsyncEngine:
    """短事务使用最新已提交读；文件行锁后的引用检查不能沿用更早的快照。

    SQLite 额外处理：
    - 用 NullPool，每次请求拿新连接，避免连接池里的旧读快照导致"刚写入的数据读不到"；
    - 连接建立时开启 WAL 与 busy_timeout，缓解读写并发争用（API 与 Worker 各一个进程）。
    """
    url = make_url(settings.database_url)
    backend = url.get_backend_name()
    if backend == "mysql":
        return create_async_engine(
            settings.database_url, echo=settings.debug, future=True,
            isolation_level="READ COMMITTED",
        )
    if backend == "sqlite":
        from sqlalchemy.pool import NullPool

        # aiosqlite 通过 connect_args 传 timeout（秒），避免写锁竞争立刻报 database is locked。
        # WAL 已由部署脚本在库文件上持久化设置；此处不再用事件钩子（异步驱动的 cursor 不是同步对象）。
        return create_async_engine(
            settings.database_url, echo=settings.debug, future=True,
            poolclass=NullPool, connect_args={"timeout": 30},
        )
    return create_async_engine(settings.database_url, echo=settings.debug, future=True)


def _build_session_maker(bind_engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    """创建可在短事务间复用的异步会话工厂。"""
    return async_sessionmaker(
        bind_engine,
        class_=AsyncSession,
        expire_on_commit=False,
        autocommit=False,
        autoflush=False,
    )


engine = _build_engine()
async_session_maker = _build_session_maker(engine)


class Base(DeclarativeBase):
    """所有 ORM 模型的基类。"""

    pass


async def close_db() -> None:
    """关闭数据库连接。"""
    await engine.dispose()
