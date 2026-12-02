"""试车来源版本谱系、签发失效级联与签发前新鲜度闸门。

并发口径：来源更正事务会更新 ``source_heads`` 指针行；复核签发事务在
同一行上 ``SELECT ... FOR UPDATE``，二者串行。若签发拿到的指针已指向
新版本数据，则旧证据算出的窗一律不能签发。
"""
import hashlib
import json

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from src.constants.workflow import Decision, ReviewStatus
from src.models.base import utcnow
from src.models.dataset import Dataset
from src.models.review import Review
from src.models.run import Run
from src.models.source import SourceHead
from src.services.audit import record


def frame_signatures(rows):
    """每架绕线架的来源记录指纹集合（含编号/批号/用途/相位）。"""
    signatures = {}
    for row in rows or []:
        record = (
            row.get("sample_id"),
            row.get("batch"),
            row.get("split"),
            round(float(row["phase_deg"]) % 360.0, 6),
        )
        signatures.setdefault(row["frame"], []).append(record)
    return {
        frame: hashlib.sha256(
            json.dumps(sorted(records), ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        for frame, records in signatures.items()
    }


def affected_frames(old_rows, new_rows):
    """两个来源版本之间内容发生变化的绕线架集合。"""
    old = frame_signatures(old_rows)
    new = frame_signatures(new_rows)
    return {frame for frame in set(old) | set(new) if old.get(frame) != new.get(frame)}


def effective_samples(review):
    """签发单上仍然有效的绕线架（已被来源更新撤销的剔除）。"""
    invalidated = set(review.invalidated_samples or [])
    return [sample for sample in (review.samples or []) if sample not in invalidated]


def is_current(db, run):
    """运行所钉住的数据版本是否仍是其来源的最新版本（不加锁，供读取展示）。"""
    dataset = db.get(Dataset, run.dataset_id)
    if dataset is None or not dataset.source_key:
        return True
    head = db.get(SourceHead, dataset.source_key)
    return head is None or head.dataset_id == run.dataset_id


def ensure_evidence_current(db, run):
    """签发前闸门：旧证据（非来源最新版本）算出的窗签不了。"""
    dataset = db.get(Dataset, run.dataset_id)
    if dataset is None:
        raise HTTPException(404, "计算所引用的数据版本不存在。")
    key = dataset.source_key
    if not key:
        return dataset
    head = db.scalar(select(SourceHead).where(SourceHead.source_key == key).with_for_update())
    if head is None:
        # 谱系指针缺失（历史数据）时不阻断；登记新更正时会重建指针。
        return dataset
    if head.dataset_id != run.dataset_id:
        raise HTTPException(
            409,
            "试车来源数据已更正为新版本，旧证据算出的相位窗不能签发；"
            "请使用最新数据重新提交计算单。",
        )
    return dataset


def _upsert_head(db, source_key, dataset_id):
    """把来源指针移动到 dataset_id，返回 (指针行, 旧指针指向的 dataset_id)。"""
    head = db.get(SourceHead, source_key)
    if head is not None:
        previous = head.dataset_id
        head.dataset_id = dataset_id
        head.updated_at = utcnow()
        db.flush()
        return head, previous
    try:
        with db.begin_nested():
            head = SourceHead(source_key=source_key, dataset_id=dataset_id)
            db.add(head)
            db.flush()
        return head, None
    except IntegrityError:
        head = db.scalar(
            select(SourceHead).where(SourceHead.source_key == source_key).with_for_update()
        )
        previous = head.dataset_id
        head.dataset_id = dataset_id
        head.updated_at = utcnow()
        db.flush()
        return head, previous


def invalidate_reviews_for_revision(db, new_dataset):
    """来源更新后，把受影响绕线架的已签发结果立即撤销；同单其余架照常。"""
    key = new_dataset.source_key
    if not key:
        return []
    # 锁定读：并发签发可能在来源指针锁交接后刚提交复核单；普通快照读在
    # REPEATABLE READ 下会漏掉它，FOR UPDATE 始终读取已提交的最新版本并加锁。
    reviews = list(
        db.scalars(
            select(Review)
            .join(Run, Run.id == Review.run_id)
            .join(Dataset, Dataset.id == Run.dataset_id)
            .where(Dataset.source_key == key, Review.decision == Decision.APPROVE.value)
            .with_for_update()
        ).all()
    )
    revoked_runs = []
    for review in reviews:
        run = db.get(Run, review.run_id)
        old_dataset = db.get(Dataset, run.dataset_id) if run else None
        affected = affected_frames(
            old_dataset.rows if old_dataset is not None else [],
            new_dataset.rows,
        )
        already = list(review.invalidated_samples or [])
        revoked = [
            sample
            for sample in (review.samples or [])
            if sample in affected and sample not in already
        ]
        if not revoked:
            continue
        review.invalidated_samples = already + revoked
        review.invalidated_at = utcnow()
        remaining = [sample for sample in review.samples if sample not in review.invalidated_samples]
        review.status = (
            ReviewStatus.INVALIDATED.value if not remaining
            else ReviewStatus.PARTIALLY_INVALIDATED.value
        )
        record(db, "system", "review_source_invalidated", review.run_id)
        for frame in revoked:
            record(db, "system", "review_frame_revoked", frame[:100])
        revoked_runs.append({"run_id": review.run_id, "revoked": revoked, "status": review.status})
    return revoked_runs


def register_revision(db, dataset, created):
    """新数据版本登记后：移动来源指针并级联失效受影响签发。

    返回 ``{"revised": bool, "invalidations": [...]}``。内容哈希命中已有
    版本（``created=False``）时不产生新版本、不触发失效。
    """
    if not created or not dataset.source_key:
        return {"revised": False, "invalidations": []}
    _head, previous = _upsert_head(db, dataset.source_key, dataset.id)
    revised = previous is not None and previous != dataset.id
    if revised:
        record(db, "system", "source_revised", dataset.id)
        invalidations = invalidate_reviews_for_revision(db, dataset)
    else:
        invalidations = []
    return {"revised": revised, "invalidations": invalidations}
