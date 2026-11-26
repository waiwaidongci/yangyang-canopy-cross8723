from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError

from src.constants.workflow import Decision, RunStatus
from src.domain.features import fit_cross_model
from src.domain.records import PENDING, TRAIN
from src.domain.switching import plan_switches
from src.models.review import Review
from src.models.run import Run
from src.models.switching import MaterialDraw, SwitchPlan
from src.services.catalog import get_dataset
from src.utils.time import utc_stamp


def _item_row(item):
    return {
        'id': item.id, 'lot_id': item.lot_id, 'seam_type': item.seam_type,
        'original_edge': item.original_edge, 'assigned_edge': item.assigned_edge,
        'switched': item.switched, 'locked': item.locked,
        'estimate_mm': round(item.estimate_mm, 4), 'status': item.status,
    }


def _draw_row(draw, replayed=False):
    return {'id': draw.id, 'plan_id': draw.plan_id, 'seam_id': draw.seam_id,
            'edge_finish': draw.edge_finish, 'version': draw.version,
            'created_at': draw.created_at, 'replayed': replayed}


def plan_info(plan):
    return {
        'id': plan.id, 'run_id': plan.run_id, 'version': plan.version,
        'material_total': plan.material_total, 'material_drawn': plan.material_drawn,
        'material_remaining': max(0, plan.material_total - plan.material_drawn),
        'suspended': plan.material_drawn > plan.material_total,
        'created_at': plan.created_at, 'updated_at': plan.updated_at,
    }


def _plan_detail(plan, draws):
    return {**plan_info(plan), 'summary': plan.summary, 'items': plan.items,
            'draws': [_draw_row(draw) for draw in draws]}


def list_plans(session):
    statement = select(SwitchPlan).order_by(SwitchPlan.id.desc()).limit(100)
    return [plan_info(plan) for plan in session.scalars(statement)]


def get_plan(session, plan_id):
    plan = session.get(SwitchPlan, plan_id)
    if plan is None:
        raise LookupError('找不到改料清单')
    draws = session.scalars(
        select(MaterialDraw).where(MaterialDraw.plan_id == plan_id).order_by(MaterialDraw.id)
    ).all()
    return _plan_detail(plan, draws)


def _approved_run(session, run_id):
    run = session.get(Run, run_id)
    review = session.get(Review, run_id)
    if run is None or run.status != RunStatus.COMPLETED:
        raise LookupError('找不到已完成的运行')
    if review is None or review.decision != Decision.APPROVED:
        raise HTTPException(409, '复核通过后才能编制改料清单')
    return run


def _model_for(session, run):
    dataset = get_dataset(session, run.dataset_id)
    train = [row for row in dataset.rows if row['split'] == TRAIN]
    return fit_cross_model(train, **run.settings), dataset


def _pending_rows(dataset):
    return [row for row in dataset.rows if row['split'] == PENDING]


def _alternatives(payload, pending):
    rows_by_id = {row['id']: row for row in pending}
    mapping = {}
    for entry in payload.alternatives:
        if entry.id in mapping:
            raise ValueError(f'缝位「{entry.id}」的备选布边重复登记。')
        if entry.id not in rows_by_id:
            raise ValueError(f'缝位「{entry.id}」不在待抽检批次中，只能为待抽缝位登记备选。')
        edges = []
        for edge in entry.edges:
            if any(not char.isprintable() for char in edge):
                raise ValueError('备选布边应为 1～64 个可显示字符。')
            if edge in edges:
                raise ValueError(f'缝位「{entry.id}」的备选布边「{edge}」重复。')
            edges.append(edge)
        if rows_by_id[entry.id]['edge_finish'] in edges:
            raise ValueError(f'缝位「{entry.id}」的备选布边不能与原做法相同。')
        mapping[entry.id] = edges
    return mapping


def create_plan(session, payload, actor):
    run = _approved_run(session, payload.run_id)
    model, dataset = _model_for(session, run)
    pending = _pending_rows(dataset)
    if not pending:
        raise ValueError('该台账没有待抽检批次，无需编制改料清单。')
    alternatives = _alternatives(payload, pending)
    items, summary = plan_switches(model, pending, alternatives, payload.material_total, locked={})
    now = utc_stamp()
    plan = SwitchPlan(
        run_id=run.id, version=1, material_total=payload.material_total, material_drawn=0,
        alternatives=[{'id': key, 'edges': edges} for key, edges in sorted(alternatives.items())],
        items=[_item_row(item) for item in items], summary=summary,
        created_by=actor.id, created_at=now, updated_at=now,
    )
    session.add(plan)
    session.commit()
    return _plan_detail(plan, [])


def _find_draw(session, plan_id, seam_id):
    return session.scalar(select(MaterialDraw).where(
        MaterialDraw.plan_id == plan_id, MaterialDraw.seam_id == seam_id))


def draw_material(session, plan_id, payload, actor):
    plan = session.get(SwitchPlan, plan_id)
    if plan is None:
        raise LookupError('找不到改料清单')
    existing = _find_draw(session, plan_id, payload.seam_id)
    if existing is not None:
        return _draw_row(existing, replayed=True)
    if payload.version != plan.version:
        raise HTTPException(409, '改料清单已重排，该版本改法失效，请按最新清单领料')
    item = next((row for row in plan.items if row['id'] == payload.seam_id), None)
    if item is None:
        raise LookupError('清单中没有该缝位')
    if not item['switched'] or item['locked']:
        raise HTTPException(409, '该缝位按原做法制作，无需领取辅料')
    claimed = session.execute(
        update(SwitchPlan)
        .where(SwitchPlan.id == plan_id,
               SwitchPlan.version == payload.version,
               SwitchPlan.material_drawn < SwitchPlan.material_total)
        .values(material_drawn=SwitchPlan.material_drawn + 1, updated_at=utc_stamp())
        .execution_options(synchronize_session=False)
    ).rowcount
    if not claimed:
        session.rollback()
        fresh = session.get(SwitchPlan, plan_id)
        if fresh.version != payload.version:
            raise HTTPException(409, '改料清单已重排，该版本改法失效，请按最新清单领料')
        raise HTTPException(409, '辅料已超领或用尽，暂停发放')
    draw = MaterialDraw(plan_id=plan_id, seam_id=payload.seam_id, edge_finish=item['assigned_edge'],
                        version=payload.version, created_by=actor.id, created_at=utc_stamp())
    session.add(draw)
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        return _draw_row(_find_draw(session, plan_id, payload.seam_id), replayed=True)
    return _draw_row(draw)


def update_inventory(session, plan_id, payload, actor):
    for _ in range(3):
        plan = session.get(SwitchPlan, plan_id)
        if plan is None:
            raise LookupError('找不到改料清单')
        draws = session.scalars(
            select(MaterialDraw).where(MaterialDraw.plan_id == plan_id).order_by(MaterialDraw.id)
        ).all()
        drawn = len(draws)
        locked = {draw.seam_id: draw.edge_finish for draw in draws}
        run = session.get(Run, plan.run_id)
        model, dataset = _model_for(session, run)
        budget = max(0, payload.material_total - drawn)
        alternatives = {entry['id']: list(entry['edges']) for entry in plan.alternatives}
        items, summary = plan_switches(model, _pending_rows(dataset), alternatives, budget, locked)
        claimed = session.execute(
            update(SwitchPlan)
            .where(SwitchPlan.id == plan_id,
                   SwitchPlan.version == plan.version,
                   SwitchPlan.material_drawn == drawn)
            .values(version=plan.version + 1, material_total=payload.material_total,
                    material_drawn=drawn, items=[_item_row(item) for item in items],
                    summary=summary, updated_at=utc_stamp())
            .execution_options(synchronize_session=False)
        ).rowcount
        if claimed:
            session.commit()
            session.refresh(plan)
            return _plan_detail(plan, draws)
        session.rollback()
    raise HTTPException(409, '盘点期间领料发生变化，请核对最新清单后重试')
