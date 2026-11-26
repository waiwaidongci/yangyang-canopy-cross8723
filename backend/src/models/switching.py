from sqlalchemy import JSON, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from src.config.database import Base


class SwitchPlan(Base):
    __tablename__ = 'switch_plans'

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(ForeignKey('analysis_runs.id'), index=True)
    version: Mapped[int] = mapped_column(default=1)
    material_total: Mapped[int] = mapped_column()
    material_drawn: Mapped[int] = mapped_column(default=0)
    alternatives: Mapped[list] = mapped_column(JSON)
    items: Mapped[list] = mapped_column(JSON)
    summary: Mapped[dict] = mapped_column(JSON)
    created_by: Mapped[int] = mapped_column(ForeignKey('accounts.id'))
    created_at: Mapped[str] = mapped_column(String(32))
    updated_at: Mapped[str] = mapped_column(String(32))


class MaterialDraw(Base):
    __tablename__ = 'material_draws'
    __table_args__ = (UniqueConstraint('plan_id', 'seam_id', name='uq_material_draw_seam'),)

    id: Mapped[int] = mapped_column(primary_key=True)
    plan_id: Mapped[int] = mapped_column(ForeignKey('switch_plans.id'), index=True)
    seam_id: Mapped[str] = mapped_column(String(64))
    edge_finish: Mapped[str] = mapped_column(String(64))
    version: Mapped[int] = mapped_column()
    created_by: Mapped[int] = mapped_column(ForeignKey('accounts.id'))
    created_at: Mapped[str] = mapped_column(String(32))
