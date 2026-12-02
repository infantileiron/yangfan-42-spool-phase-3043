"""试车来源完整性筛查。

业务口径（与任务规则一一对应）：

1. 同一次试车的记录被抄进参考（拟合）批与复验（验收）批时，即使换了
   ``sample_id`` 或批号，其绕线架与编码器相位内容仍然相同，命中率会被虚高。
   因此试车同一性按“架号 + 相位内容”判定，不依赖可随意改写的编号。
2. 同一试车号（批号）只能进入拟合或验收一边。批号内测次序号出现断号
   （缺号）时，该批记录不可信，整批先搁置，不参与拟合与命中率评估。
3. 两边争用同一试车时，只依据来源同一性做“整批”取舍：凡是卷入争用或
   缺号的批号整体搁置，不挑记录、更不看相位数值或命中率高低。剔除后
   独立批数量/测次不足的绕线架标记为 ``待补测``。

本模块只做纯数据筛查，不访问数据库，便于直接单测。
"""
import re
from collections import defaultdict
from dataclasses import dataclass, field

from .observations import ReelRun

# 与 observations.group_angles 保持同一套独立批门槛。
MIN_BATCHES_PER_SPLIT = 2
MIN_ANGLES = {"参考": 48, "复验": 24}

PENDING_RETEST = "待补测"

# 搁置原因码（结构化诊断用，中文说明由 reason_text 生成）。
GAP = "sequence_gap"
SEQUENCE_DUPLICATE = "sequence_duplicate"
CROSS_SPLIT_BATCH = "batch_cross_split"
CONTENTION = "cross_split_trial_contention"

_SEQ_TAIL = re.compile(r"(\d+)\s*$")
PHASE_ROUND = 6


def phase_key(phase_deg):
    """相位的规范同一性值：归一到 [0, 360) 并消除浮点尾差。"""
    return round(float(phase_deg) % 360.0, PHASE_ROUND)


def trial_fingerprint(row):
    """与编号/批号/用途标签无关的试车记录指纹。

    复制记录时样本编号可以换，但同架的落纱相位内容不会变；若来源表
    自带稳定的“试车号”列，则以试车号为权威同一性。
    """
    trial_no = row.get("_trial_no")
    if trial_no:
        return ("trial", row["frame"], str(trial_no))
    return ("phase", row["frame"], phase_key(row["phase_deg"]))


def trailing_sequence(sample_id):
    """取测次编号末尾的数字作为批内序号；没有数字则无法判定缺号。"""
    match = _SEQ_TAIL.search(str(sample_id))
    return int(match.group(1)) if match else None


@dataclass
class BatchScreen:
    batch: str
    frame: str
    split: str
    rows: list
    indices: list | None = None
    gaps: list = field(default_factory=list)
    duplicate_indices: list = field(default_factory=list)
    splits: set = field(default_factory=set)
    quarantined: bool = False
    reasons: list = field(default_factory=list)
    contested_with: list = field(default_factory=list)

    @property
    def size(self):
        return len(self.rows)

    def reel_run(self):
        return ReelRun(self.batch, tuple(r["phase_deg"] % 360 for r in self.rows))

    def report(self):
        return {
            "batch": self.batch,
            "frame": self.frame,
            "split": self.split,
            "size": self.size,
            "sequence_indices": self.indices,
            "missing_numbers": self.gaps,
            "duplicate_numbers": self.duplicate_indices,
            "splits": sorted(self.splits),
            "quarantined": self.quarantined,
            "reasons": self.reasons,
            "contested_with": self.contested_with,
        }


@dataclass
class FrameScreen:
    frame: str
    batches: list

    def __post_init__(self):
        self._by_name = {b.batch: b for b in self.batches}

    @property
    def quarantined_batches(self):
        return [b for b in self.batches if b.quarantined]

    @property
    def active_batches(self):
        return [b for b in self.batches if not b.quarantined]

    def batches_of(self, split, active_only=True):
        items = self.active_batches if active_only else self.batches
        return [b for b in items if split in b.splits and len(b.splits) == 1 and b.split == split]

    def count_angles(self, split, active_only=True):
        return sum(b.size for b in self.batches_of(split, active_only))

    def raw_sufficient(self):
        for split, minimum in MIN_ANGLES.items():
            batches = self.batches_of(split, active_only=False)
            if len(batches) < MIN_BATCHES_PER_SPLIT or self.count_angles(split, active_only=False) < minimum:
                return False
        return True

    def active_sufficient(self):
        for split, minimum in MIN_ANGLES.items():
            batches = self.batches_of(split, active_only=True)
            if len(batches) < MIN_BATCHES_PER_SPLIT or self.count_angles(split, active_only=True) < minimum:
                return False
        return True

    def shortfall_message(self):
        for split, minimum in MIN_ANGLES.items():
            batches = self.batches_of(split, active_only=False)
            if len(batches) < MIN_BATCHES_PER_SPLIT or self.count_angles(split, active_only=False) < minimum:
                return (f"{self.frame} 的{split}组至少需要 {MIN_BATCHES_PER_SPLIT} 批、"
                        f"{minimum} 条角度测次。")
        return f"{self.frame} 的有效独立批不足。"

    def blocking_summary(self):
        """供“待补测”行使用的中文依据。"""
        parts = []
        for batch in self.quarantined_batches:
            if GAP in batch.reasons:
                missing = "、".join(str(n) for n in batch.gaps[:10])
                extra = " 等" if len(batch.gaps) > 10 else ""
                parts.append(f"批号 {batch.batch} 序号缺号（缺 {missing}{extra}），整批搁置")
            if SEQUENCE_DUPLICATE in batch.reasons:
                dup = "、".join(str(n) for n in batch.duplicate_indices[:10])
                parts.append(f"批号 {batch.batch} 批内序号重复（{dup}），编号口径不成立，整批搁置")
            if CROSS_SPLIT_BATCH in batch.reasons:
                parts.append(f"试车号 {batch.batch} 同时挂在参考与复验两边，整批搁置")
            if CONTENTION in batch.reasons:
                others = []
                for link in batch.contested_with:
                    for item in link.get("batches", []):
                        if item["batch"] != batch.batch:
                            others.append(f"{item['split']}批 {item['batch']}")
                target = "、".join(dict.fromkeys(others)) or "另一侧批号"
                parts.append(f"批号 {batch.batch} 与{target}争用同一试车，整批搁置")
        if not self.active_sufficient():
            detail = []
            for split, minimum in MIN_ANGLES.items():
                batches = self.batches_of(split, active_only=True)
                detail.append(f"{split}剩 {len(batches)} 批/{self.count_angles(split)} 条"
                              f"（要求至少 {MIN_BATCHES_PER_SPLIT} 批/{minimum} 条）")
            parts.append("搁置后独立批不足（" + "，".join(detail) + "），待补测")
        return "；".join(parts) or "完整性核查未通过，独立批不足，待补测"

    def report(self):
        return {
            "policy": "同一试车仅可归属拟合或验收一边；缺号批与争用批整批搁置；取舍只依据来源同一性",
            "frame": self.frame,
            "raw_sufficient": self.raw_sufficient(),
            "active_sufficient": self.active_sufficient(),
            "quarantined_batches": [b.report() for b in self.quarantined_batches],
            "contested_trials": self.contested_trials,
            "active_batches": [
                {"batch": b.batch, "split": b.split, "size": b.size}
                for b in sorted(self.active_batches, key=lambda b: b.batch)
            ],
        }


def _audit_sequence(batch: BatchScreen):
    indices = [trailing_sequence(row["sample_id"]) for row in batch.rows]
    if any(index is None for index in indices):
        batch.indices = None
        return
    batch.indices = indices
    unique = set(indices)
    if len(unique) != len(indices):
        counts = {}
        for index in indices:
            counts[index] = counts.get(index, 0) + 1
        batch.duplicate_indices = sorted(n for n, count in counts.items() if count > 1)
        batch.gaps = sorted(n for n in range(min(unique), max(unique) + 1) if n not in unique)
        if batch.gaps:
            batch.reasons.append(GAP)
        batch.reasons.append(SEQUENCE_DUPLICATE)
        return
    if indices:
        batch.gaps = sorted(set(range(min(indices), max(indices) + 1)) - unique)
        if batch.gaps:
            batch.reasons.append(GAP)


def screen_rows(rows):
    """筛查全部记录，返回 ``{frame: FrameScreen}``（按架号排序）。"""
    by_frame = defaultdict(list)
    for row in rows:
        by_frame[row["frame"]].append(row)

    screens = {}
    for frame in sorted(by_frame):
        frame_rows = sorted(by_frame[frame], key=lambda item: item["sample_id"])
        grouped = defaultdict(list)
        for row in frame_rows:
            grouped[row["batch"]].append(row)

        batches = []
        for batch_name in sorted(grouped):
            batch_rows = grouped[batch_name]
            splits = {row["split"] for row in batch_rows}
            single_split = next(iter(splits)) if len(splits) == 1 else None
            batch = BatchScreen(
                batch=batch_name,
                frame=frame,
                split=single_split or "/".join(sorted(splits)),
                rows=batch_rows,
                splits=splits,
            )
            _audit_sequence(batch)
            if len(splits) > 1:
                batch.reasons.append(CROSS_SPLIT_BATCH)
            batches.append(batch)

        screen = FrameScreen(frame=frame, batches=batches)

        # 记录级同一性：指纹 -> 出现位置（跨 split 即争用）。
        occurrences = defaultdict(list)
        for batch in batches:
            for row in batch.rows:
                occurrences[trial_fingerprint(row)].append({
                    "sample_id": row["sample_id"], "batch": batch.batch,
                    "split": row["split"],
                })

        contested_trials = []
        involved = defaultdict(set)  # batch_name -> set(contested fingerprint)
        for fingerprint, places in occurrences.items():
            sides = {place["split"] for place in places}
            if len(sides) < 2:
                continue
            entry = {
                "fingerprint": list(fingerprint),
                "occurrences": places,
                "batches": [
                    {"split": split, "batch": batch_name}
                    for split in sorted(sides)
                    for batch_name in sorted({p["batch"] for p in places if p["split"] == split})
                ],
            }
            contested_trials.append(entry)
            for place in places:
                involved[place["batch"]].add(fingerprint)

        screen.contested_trials = contested_trials

        by_name = screen._by_name
        for entry in contested_trials:
            for link_batch in {item["batch"] for item in entry["batches"]}:
                batch = by_name[link_batch]
                if CONTENTION not in batch.reasons:
                    batch.reasons.append(CONTENTION)
                batch.contested_with.append({
                    "fingerprint": entry["fingerprint"],
                    "batches": entry["batches"],
                })

        for batch in batches:
            if batch.reasons:
                batch.quarantined = True

        screens[frame] = screen
    return screens
