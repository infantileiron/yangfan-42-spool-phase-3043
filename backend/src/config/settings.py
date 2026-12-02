import os
from pathlib import Path

from redis import Redis
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./workbench_local.db")
engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_recycle=240,
    # SQLite 测试/本地开发时允许跨线程使用同一连接；MySQL 驱动忽略该参数。
    connect_args={"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {},
)
Session = sessionmaker(engine, expire_on_commit=False)
redis = Redis.from_url(
    os.getenv("REDIS_URL", "redis://localhost:6379/0"),
    socket_timeout=3, socket_connect_timeout=3,
)
JWT_SECRET = os.getenv("JWT_SECRET", "local-development-secret-change-me-32+chars")
JWT_ISSUER = os.getenv("JWT_ISSUER", "yangfan-42-spool-phase")
ARTIFACTS = Path(os.getenv("ARTIFACTS_DIR", "/artifacts"))
SEED_DEMO = os.getenv("SEED_DEMO", "false").lower() == "true"
