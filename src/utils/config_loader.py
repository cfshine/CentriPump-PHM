"""项目配置：默认使用项目 data 目录内的 SQLite。"""
from functools import lru_cache
from pathlib import Path
from dotenv import load_dotenv
from pydantic_settings import BaseSettings, SettingsConfigDict


def find_project_root(start: Path | None = None) -> Path:
    here = (start or Path(__file__)).resolve()
    for parent in (here.parent, *here.parents):
        if (parent / "pyproject.toml").is_file():
            return parent
    return here.parents[2]


PROJECT_PATH = find_project_root()
ENV_PATH = PROJECT_PATH / ".env"
load_dotenv(ENV_PATH)


class Setting(BaseSettings):
    DATABASE_PATH: str = "data/scada.db"
    DATABASE_TIMEOUT: float = 30
    DEBUG: bool = False
    model_config = SettingsConfigDict(env_file=ENV_PATH, env_file_encoding="utf-8", extra="ignore")

    def get_database_url(self) -> str:
        if self.DATABASE_PATH == ":memory:":
            return "sqlite+pysqlite:///:memory:"
        path = Path(self.DATABASE_PATH).expanduser()
        if not path.is_absolute():
            path = PROJECT_PATH / path
        return f"sqlite+pysqlite:///{path.resolve().as_posix()}"


@lru_cache(maxsize=1)
def get_settings() -> Setting:
    return Setting()


settings = get_settings()
