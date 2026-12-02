"""Initial schema for a fresh Compose volume."""
from sqlalchemy import inspect, select, text
from sqlalchemy.orm import sessionmaker

from src.models.account import Account
from src.models.audit import Event
from src.models.dataset import Dataset
from src.models.review import Review
from src.models.run import Run
from src.models.source import SourceHead

SCHEMA = (Account, Dataset, Run, Review, Event, SourceHead)

# 旧卷上 create_all 不会补列；这里按方言幂等补齐治理字段。
_EXTRA_COLUMNS = {
    "datasets": {
        "source_key": "VARCHAR(160) NULL",
    },
    "reviews": {
        "invalidated_samples": "JSON",
        "status": "VARCHAR(32) NOT NULL DEFAULT 'active'",
        "invalidated_at": "DATETIME NULL",
    },
}

_EXTRA_COLUMNS_SQLITE = {
    "datasets": {
        "source_key": "VARCHAR(160) NULL",
    },
    "reviews": {
        "invalidated_samples": "TEXT",
        "status": "VARCHAR(32) NOT NULL DEFAULT 'active'",
        "invalidated_at": "DATETIME NULL",
    },
}


def _ensure_columns(engine):
    expected = _EXTRA_COLUMNS_SQLITE if engine.dialect.name == "sqlite" else _EXTRA_COLUMNS
    inspector = inspect(engine)
    # 第一阶段：幂等补列。DDL 在 MySQL/MariaDB 上会隐式提交，单独成块。
    with engine.begin() as conn:
        for table, columns in expected.items():
            if not inspector.has_table(table):
                continue
            existing = {column["name"] for column in inspector.get_columns(table)}
            for name, ddl in columns.items():
                if name not in existing:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))
    # 第二阶段：历史行默认值回填，使用独立 DML 事务确保落库。
    # 列在第一阶段后必然存在（新库由 create_all 直接建全）；UPDATE 本身幂等。
    with engine.begin() as conn:
        conn.execute(text("UPDATE reviews SET status = 'active' WHERE status IS NULL"))
        empty_list = "JSON_ARRAY()" if engine.dialect.name != "sqlite" else "'[]'"
        conn.execute(text(
            f"UPDATE reviews SET invalidated_samples = {empty_list} "
            "WHERE invalidated_samples IS NULL"
        ))


def _backfill_lineage(engine):
    """旧卷数据没有来源键/指针：按数据集名称归并来源，并为每个来源补最新指针。"""
    with engine.begin() as conn:
        conn.execute(text("UPDATE datasets SET source_key = name WHERE source_key IS NULL"))
    maker = sessionmaker(engine, expire_on_commit=False)
    with maker.begin() as db:
        keys = list(db.scalars(select(Dataset.source_key).where(Dataset.source_key.is_not(None)).distinct()))
        for key in keys:
            if db.get(SourceHead, key) is not None:
                continue
            latest = db.scalar(
                select(Dataset)
                .where(Dataset.source_key == key)
                .order_by(Dataset.created_at.desc(), Dataset.id.desc())
                .limit(1)
            )
            if latest is not None:
                db.add(SourceHead(source_key=key, dataset_id=latest.id))


def migrate(engine):
    tables = [model.__table__ for model in SCHEMA]
    Account.metadata.create_all(engine, tables=tables)
    _ensure_columns(engine)
    _backfill_lineage(engine)
