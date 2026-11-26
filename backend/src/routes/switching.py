from fastapi import APIRouter

from src.controllers.dependencies import Actor, Db, Writer
from src.schemas.switching import DrawCreate, InventoryUpdate, SwitchPlanCreate
from src.services import switching

router = APIRouter(prefix='/switch-plans')


@router.post('', status_code=201)
def create(payload: SwitchPlanCreate, session: Db, actor: Writer):
    return switching.create_plan(session, payload, actor)


@router.get('')
def list_all(session: Db, actor: Actor):
    return switching.list_plans(session)


@router.get('/{plan_id}')
def detail(plan_id: int, session: Db, actor: Actor):
    return switching.get_plan(session, plan_id)


@router.post('/{plan_id}/draws', status_code=201)
def draw(plan_id: int, payload: DrawCreate, session: Db, actor: Writer):
    return switching.draw_material(session, plan_id, payload, actor)


@router.post('/{plan_id}/inventory')
def inventory(plan_id: int, payload: InventoryUpdate, session: Db, actor: Writer):
    return switching.update_inventory(session, plan_id, payload, actor)
