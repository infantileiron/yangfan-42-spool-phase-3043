from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.business.profile import PROFILE
from src.config.settings import Session
from src.models.dataset import Dataset
from src.schemas.resources import dataset_view
from src.services import sources
from src.services.audit import record
from src.utils.csv_data import digest, parse_csv


# 导入请求里可能携带的来源谱系字段别名（不同任务口径的命名兜底）。
REPLACES_ALIASES = (
    "replaces_dataset_id", "replaces", "supersedes_dataset_id", "supersedes",
    "source_dataset_id", "correction_of", "based_on", "parent_dataset_id",
    "previous_dataset_id",
)
SOURCE_KEY_ALIASES = ("source_key", "source_id", "lineage_key", "source")


def require(db, dataset_id):
    dataset = db.get(Dataset, dataset_id)
    if dataset is None:
        raise HTTPException(404, "数据版本不存在。")
    return dataset


def list_datasets():
    with Session() as db:
        return [dataset_view(row) for row in db.scalars(select(Dataset).order_by(Dataset.created_at.desc(), Dataset.id.desc()))]


def resolve_lineage(body):
    """从导入请求中解析 (source_key, replaces_id)。"""
    source_key = getattr(body, "source_key", None)
    replaces_id = getattr(body, "replaces_dataset_id", None)
    extras = getattr(body, "model_extra", None) or {}
    for alias in SOURCE_KEY_ALIASES:
        if not source_key and extras.get(alias):
            source_key = str(extras[alias])
    for alias in REPLACES_ALIASES:
        if not replaces_id and extras.get(alias):
            replaces_id = str(extras[alias])
    return (source_key or None), (replaces_id or None)


def save_in(db, name, rows, author, audit=True, source_key=None, replaces_id=None):
    checksum = digest(rows)
    existing = db.scalar(select(Dataset).where(Dataset.checksum == checksum))
    if existing is not None:
        return existing, False
    lineage_key = source_key or name
    if replaces_id:
        parent = db.get(Dataset, replaces_id)
        if parent is not None:
            lineage_key = source_key or parent.source_key or parent.name
    item = Dataset(name=name, checksum=checksum, rows=rows, author=author, source_key=lineage_key)
    try:
        with db.begin_nested():
            db.add(item)
            db.flush()
    except IntegrityError:
        existing = db.scalar(select(Dataset).where(Dataset.checksum == checksum).with_for_update())
        if existing is None:
            raise
        return existing, False
    if audit:
        record(db, author, "dataset_imported", item.id)
    # 登记来源指针；若这是同一来源的更正版本，级联失效受影响签发。
    lineage = sources.register_revision(db, item, True)
    item._lineage = lineage  # type: ignore[attr-defined]
    return item, True


def ingest(name, contents, author, lineage=None):
    try:
        rows = parse_csv(contents, PROFILE["columns"])
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    source_key, replaces_id = lineage or (None, None)
    with Session.begin() as db:
        item, created = save_in(
            db, name, rows, author,
            source_key=source_key, replaces_id=replaces_id,
        )
        lineage_info = getattr(item, "_lineage", {"revised": False, "invalidations": []})
        payload = {**dataset_view(item), "created": created}
        payload["source_revised"] = bool(lineage_info.get("revised"))
        payload["invalidations"] = lineage_info.get("invalidations", [])
        return payload


def correct(dataset_id, body, author):
    """以已有数据版本为来源登记更正 CSV：同一谱系、立即失效受影响签发。"""
    try:
        rows = parse_csv(body.csv, PROFILE["columns"])
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    with Session.begin() as db:
        original = require(db, dataset_id)
        name = body.name or original.name
        item, created = save_in(
            db, name, rows, author, audit=False,
            source_key=original.source_key or original.name, replaces_id=original.id,
        )
        if created:
            record(db, author, "dataset_corrected", item.id)
        lineage_info = getattr(item, "_lineage", {"revised": False, "invalidations": []})
        payload = {**dataset_view(item), "created": created, "correction_of": original.id}
        payload["source_revised"] = bool(lineage_info.get("revised"))
        payload["invalidations"] = lineage_info.get("invalidations", [])
        return payload
