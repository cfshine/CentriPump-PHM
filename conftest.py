"""pytest 引导。

把项目根加入 sys.path，使以下两种导入都成立：
    from src.schemas.state import DiagnosisState
    from rules.thresholds import TEMP_TRIP_C

这样不需要打包（pyproject/install）也能直接跑测试。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


import pytest


@pytest.fixture(autouse=True)
def isolate_business_database(monkeypatch):
    """测试证据和调用记录不写入开发环境业务库。"""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from src.utils import database
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "session_creater", sessionmaker(bind=engine))
    yield
    engine.dispose()
