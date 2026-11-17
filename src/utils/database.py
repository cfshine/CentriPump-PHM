"""SQLite 业务数据连接；与 LangGraph checkpoint 数据库分开。"""
from contextlib import contextmanager
from pathlib import Path
from sqlalchemy import create_engine, event
from sqlalchemy.engine import make_url
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy.pool import StaticPool
from src.utils.config_loader import settings

DATABASE_URL = settings.get_database_url()
if settings.DATABASE_PATH != ":memory:":
    Path(make_url(DATABASE_URL).database).parent.mkdir(parents=True, exist_ok=True)
engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False, "timeout": settings.DATABASE_TIMEOUT},
    **({"poolclass": StaticPool} if settings.DATABASE_PATH == ":memory:" else {}),
    echo=settings.DEBUG,
)


@event.listens_for(engine, "connect")
def configure_sqlite(connection, _):
    cursor = connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.execute("PRAGMA journal_mode=WAL")
    cursor.close()


Base = declarative_base()
session_creater = sessionmaker(bind=engine, autocommit=False, autoflush=False)


def initialize_database() -> None:
    from src.sub_agents.data_agent import repository  # 注册 ORM 表
    Base.metadata.create_all(engine)


@contextmanager
def get_db_session():
    session = session_creater()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
