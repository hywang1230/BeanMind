"""BeanMind 5.0 单机应用配置（零 AI/LLM 配置）。"""

import os
from pathlib import Path

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).parent.parent.parent.resolve()


class Settings(BaseSettings):
    """单机运行、账本路径与可选后台周期/汇率调度配置。"""

    DATA_DIR: Path = Path("./data")
    LEDGER_FILE: Path = Path("./data/ledger/main.beancount")
    DATABASE_FILE: Path = Path("./data/beanmind.db")

    SCHEDULER_ENABLED: bool = True
    SCHEDULER_HOUR: int = 12
    SCHEDULER_MINUTE: int = 0
    SCHEDULER_TIMEZONE: str = "Asia/Shanghai"

    API_HOST: str = "0.0.0.0"
    API_PORT: int = 8000
    DEBUG: bool = False
    CORS_ORIGINS: str = "http://localhost:5173,http://localhost:3000"
    LOG_LEVEL: str = "INFO"
    LOG_DIR: Path = Path("./logs")

    model_config = SettingsConfigDict(
        env_file=None if os.environ.get("PYTHON_DOTENV_DISABLED") == "1" else ".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    @model_validator(mode="after")
    def resolve_paths(self) -> "Settings":
        for name in ("DATA_DIR", "LEDGER_FILE", "DATABASE_FILE", "LOG_DIR"):
            path = getattr(self, name)
            if not path.is_absolute():
                object.__setattr__(self, name, (PROJECT_ROOT / path).resolve())
        return self

    @property
    def cors_origins_list(self) -> list[str]:
        return [origin.strip() for origin in self.CORS_ORIGINS.split(",") if origin.strip()]

    @property
    def ledger_root(self) -> Path:
        return self.LEDGER_FILE.parent

    def ensure_directories(self) -> None:
        self.DATA_DIR.mkdir(parents=True, exist_ok=True)
        self.ledger_root.mkdir(parents=True, exist_ok=True)
        self.LOG_DIR.mkdir(parents=True, exist_ok=True)


def load_settings() -> Settings:
    return Settings()
