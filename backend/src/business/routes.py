from fastapi import APIRouter, HTTPException

from src.config.settings import Session
from src.constants.workflow import Decision, Stage
from src.schemas.resources import review_view
from src.services import sources
from src.services.reviews import lookup
from src.services.runs import require

router = APIRouter()


@router.get("/domain/spool-recheck/{run_id}", summary="读取绕线架相位复验和签发工位")
def spool_recheck(run_id: str):
    with Session() as db:
        run = require(db, run_id)
        if run.status != Stage.SUCCEEDED.value or run.result is None:
            raise HTTPException(409, "计算完成后才能读取落纱相位复验单。")
        result = run.result
        review = lookup(db, run_id)
        approved = review is not None and review.decision == Decision.APPROVE.value
        authorized = set(sources.effective_samples(review)) if approved else set()
        revoked = set(review.invalidated_samples or []) if review is not None else set()
        cards = []
        for card in result["cards"]:
            is_issuable = card["decision"] == "待签复验窗口"
            released = is_issuable and card["sample_id"] in authorized
            if card["sample_id"] in revoked:
                issue_state = "revoked"
            elif released:
                issue_state = "released"
            else:
                issue_state = "pending"
            cards.append({**card, "released": released, "issue_state": issue_state})
        return {
            "run_id": run.id,
            "rows": result["rows"],
            "window_width": result["window_width"],
            "frame_cards": cards,
            "review": review_view(review) if review is not None else None,
            "evidence_current": sources.is_current(db, run),
        }
