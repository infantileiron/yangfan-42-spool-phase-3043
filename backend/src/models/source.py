from datetime import datetime

from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from src.models.base import Base, utcnow


class SourceHead(Base):
    """逻辑试车来源（同名/显式谱系）当前登记的最新数据版本。

    签发前以 ``SELECT ... FOR UPDATE`` 锁定本行，与来源更正事务串行化，
    保证“计算与更正并发时，旧证据的窗签不出去”。
    """

    __tablename__ = "source_heads"
    source_key: Mapped[str] = mapped_column(String(160), primary_key=True)
    dataset_id: Mapped[str] = mapped_column(String(36), ForeignKey("datasets.id"), index=True)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow)
