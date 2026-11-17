"""SQLite 落库、主键、事务和设备/窗口查询的集成验证。"""

import pytest
from sqlalchemy import create_engine, select, func
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool


@pytest.fixture
def sqlite_db(monkeypatch):
    import src.utils.database as db
    from src.sub_agents.data_agent.repository import ScadaTelemetry
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    monkeypatch.setattr(db, "engine", engine)
    monkeypatch.setattr(db, "session_creater", sessionmaker(bind=engine))
    db.initialize_database()
    yield db, ScadaTelemetry
    engine.dispose()


def test_sqlite_case_seed_and_query(sqlite_db, tmp_path, monkeypatch):
    import scripts.run_demo as demo
    from src.sub_agents.data_agent.data_tools import query_scada_telemetry
    db, model = sqlite_db
    (tmp_path / "data/sample_inputs").mkdir(parents=True)
    (tmp_path / "data/manuals").mkdir()
    monkeypatch.setattr(demo, "ROOT", tmp_path)
    csv_path, _ = demo.create_case()
    demo.seed_sqlite(csv_path)
    demo.seed_sqlite(csv_path)
    with db.get_db_session() as session:
        assert session.scalar(select(func.count()).select_from(model)) == 361
        assert session.scalar(select(model.id).limit(1)) is not None
    rows = query_scada_telemetry("PUMP-DEMO-BEARING-01", "2026-11-17T00:10:00", "2026-11-17T00:10:10")
    assert len(rows) == 3
    assert rows[0]["operating_state"] == "DEGRADING"
    assert not query_scada_telemetry("OTHER", "2026-11-17T00:00:00", "2026-11-17T00:30:00")


def test_sqlite_transaction_rollback(sqlite_db):
    from datetime import datetime
    db, model = sqlite_db
    with pytest.raises(RuntimeError):
        with db.get_db_session() as session:
            session.add(model(device_id="ROLLBACK", timestamp=datetime(2026, 1, 1),
                flow_rate=100, press_out=.312, press_in=.02, temp_de=45, temp_nde=45,
                vib_rms_de=1.4, vib_rms_nde=1.4, motor_current=22.5))
            session.flush()
            raise RuntimeError("rollback")
    with db.get_db_session() as session:
        assert session.scalar(select(func.count()).select_from(model)) == 0


def test_sqlite_paths_are_independent_of_cwd(tmp_path, monkeypatch):
    from src.utils.config_loader import PROJECT_PATH, Setting
    from sqlalchemy.engine import make_url
    monkeypatch.chdir(tmp_path)
    settings = Setting(_env_file=None, DATABASE_PATH="data/example.db")
    assert make_url(settings.get_database_url()).database == (PROJECT_PATH / "data/example.db").as_posix()
    assert Setting(_env_file=None, DATABASE_PATH=":memory:").get_database_url() == "sqlite+pysqlite:///:memory:"
