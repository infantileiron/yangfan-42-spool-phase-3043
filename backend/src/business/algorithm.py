from .density import CONCENTRATION, CircularDensity
from .dispatch import frame_card
from .integrity import PENDING_RETEST, screen_rows
from .windows import find_windows


def _pending_frame(screen):
    """完整性筛查后独立批不足：该架标记待补测，其余绕线架照常计算。"""
    row = {
        "sample_id": screen.frame,
        "windows": 0,
        "mass": 0.0,
        "blind_share": 0.0,
        "blind_count": screen.count_angles("复验", active_only=True),
        "primary_center": None,
        "primary_wraps": False,
        "decision": PENDING_RETEST,
        "reason": screen.blocking_summary(),
        "quarantined_batches": len(screen.quarantined_batches),
    }
    card = {
        **row,
        "windows_detail": [],
        "by_batch": [],
        "phase_grid": [],
        "integrity": screen.report(),
    }
    return row, card


def analyze(rows, parameter):
    screens = screen_rows(rows)
    output = []
    cards = []
    for frame in sorted(screens):
        screen = screens[frame]
        if not screen.quarantined_batches and not screen.raw_sufficient():
            # 没有完整性问题但测次/批数本身不足：保持原口径，任务 failed 并给诊断。
            raise ValueError(screen.shortfall_message())
        if screen.quarantined_batches and not screen.active_sufficient():
            row, card = _pending_frame(screen)
            output.append(row)
            cards.append(card)
            continue

        groups = {"参考": [], "复验": []}
        for batch in screen.active_batches:
            groups[batch.split].append(batch.reel_run())
        training = [angle for batch in groups["参考"] for angle in batch.angles]
        model = CircularDensity(training)
        windows = find_windows(model, parameter)
        row, card = frame_card(frame, groups["复验"], windows, model)
        quarantined = len(screen.quarantined_batches)
        if quarantined:
            note = f"完整性核查搁置 {quarantined} 个问题批号，仅以独立批计算。"
            row["reason"] = f"{row['reason']}；{note}"
        row["quarantined_batches"] = quarantined
        card["reason"] = row["reason"]
        card["quarantined_batches"] = quarantined
        card["integrity"] = screen.report()
        output.append(row)
        cards.append(card)
    passed = sum(row["decision"] == "待签复验窗口" for row in output)
    pending = sum(row["decision"] == PENDING_RETEST for row in output)
    shelved = sum(row.get("quarantined_batches", 0) for row in output)
    return {
        "summary": f"{len(output)} 台绕线架，{passed} 台进入复验窗口签发。",
        "rows": output,
        "metrics": [
            {"label": "von Mises 核浓度", "value": CONCENTRATION},
            {"label": "绕线架", "value": len(output)},
            {"label": "待签绕线架", "value": passed},
            {"label": "待补测绕线架", "value": pending},
            {"label": "搁置批号", "value": shelved},
            {"label": "首选窗口跨零的绕线架", "value": sum(row["primary_wraps"] for row in output)},
        ],
        "notes": [
            "角度根据编码器原点计量；0° 与 360° 代表同一相位。",
            "同一试车号只能进入拟合或验收一边；缺号批与争用批整批搁置，独立批不足时待补测。",
            "窗口供复验班安排测次，模型来自模拟试验，不能作为绕线架控制器的运行参数。",
        ],
        "cards": cards,
        "window_width": parameter,
    }
