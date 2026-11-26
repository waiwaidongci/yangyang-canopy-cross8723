"""改料清单的接口流转：复核门槛、领料、盘点重排与并发口径。"""

import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from migrations.bootstrap import bootstrap
from src.config.database import Session
from src.constants.workflow import Role
from src.domain.project import demo_rows
from src.main import app
from src.models.account import Account
from src.services.catalog import add_dataset
from src.utils.security import hash_password

PASSWORD = 'Demo-2611!'
EDGES = {'平缝': ['折边', '锁边', '热切边'], '搭接缝': ['折边', '锁边', '热切边']}


@pytest.fixture(scope='session')
def client():
    bootstrap()
    with Session.begin() as session:
        for role in Role:
            session.add(Account(email=f'{role.value}@demo.local', role=role,
                                password_hash=hash_password(PASSWORD)))
    with TestClient(app) as test_client:
        yield test_client


def token(client, email):
    response = client.post('/api/auth/login', json={'email': email, 'password': PASSWORD})
    assert response.status_code == 200, response.text
    return {'Authorization': f"Bearer {response.json()['access_token']}"}


@pytest.fixture()
def analyst(client):
    return token(client, 'analyst@demo.local')


@pytest.fixture()
def admin(client):
    return token(client, 'admin@demo.local')


@pytest.fixture()
def viewer(client):
    return token(client, 'viewer@demo.local')


def make_dataset():
    with Session.begin() as session:
        owner = session.scalar(select(Account).where(Account.email == 'admin@demo.local'))
        name = f'测试台账-{uuid.uuid4().hex[:8]}'
        dataset = add_dataset(session, name, demo_rows(), owner.id)
        return dataset.id


def make_run(client, analyst, admin, approve=True):
    dataset_id = make_dataset()
    run = client.post('/api/runs', headers=analyst,
                      json={'label': '交叉运行', 'dataset_id': dataset_id}).json()
    if approve:
        response = client.post(f"/api/runs/{run['id']}/review", headers=admin,
                               json={'decision': 'approved', 'note': '复核通过'})
        assert response.status_code == 201, response.text
    return run['id']


def demo_alternatives(client, admin, run_id):
    detail = client.get(f'/api/runs/{run_id}', headers=admin).json()
    queue = next(table for table in detail['result']['tables'] if table['key'] == 'pending_queue')
    alternatives = []
    for row in queue['rows']:
        edges = EDGES.get(row['seam_type'])
        if edges and row['edge_finish'] in edges:
            alternatives.append({'id': row['id'],
                                 'edges': [edge for edge in edges if edge != row['edge_finish']]})
    return alternatives, queue['rows']


def make_plan(client, analyst, admin, material_total=2):
    run_id = make_run(client, analyst, admin)
    alternatives, queue = demo_alternatives(client, admin, run_id)
    response = client.post('/api/switch-plans', headers=analyst, json={
        'run_id': run_id, 'material_total': material_total, 'alternatives': alternatives})
    assert response.status_code == 201, response.text
    return response.json(), queue


def test_plan_requires_approved_run(client, analyst, admin):
    run_id = make_run(client, analyst, admin, approve=False)
    response = client.post('/api/switch-plans', headers=analyst,
                           json={'run_id': run_id, 'material_total': 2, 'alternatives': []})
    assert response.status_code == 409


def test_plan_respects_budget_support_and_objective(client, analyst, admin):
    plan, queue = make_plan(client, analyst, admin, material_total=2)
    items = plan['items']
    assert len(items) == len(queue) == 27
    switched = [item for item in items if item['switched']]
    assert 0 < len(switched) <= 2
    assert all(item['status'] == '启用交叉' for item in switched)
    assert all(item['assigned_edge'] != item['original_edge'] for item in switched)
    keep_peak = max(row['cross_mm'] for row in queue)
    assert plan['summary']['最高估计峰高（mm）'] <= keep_peak
    assert plan['version'] == 1 and plan['material_drawn'] == 0
    assert plan['material_remaining'] == 2


def test_plan_is_deterministic(client, analyst, admin):
    first, _ = make_plan(client, analyst, admin, material_total=3)
    second, _ = make_plan(client, analyst, admin, material_total=3)
    assert first['items'] == second['items']


def test_alternative_validation_is_actionable(client, analyst, admin):
    run_id = make_run(client, analyst, admin)
    bad_id = client.post('/api/switch-plans', headers=analyst, json={
        'run_id': run_id, 'material_total': 1,
        'alternatives': [{'id': 'RA-P99-01', 'edges': ['锁边']}]}).json()
    assert '不在待抽检批次中' in bad_id['detail']
    same_edge = client.post('/api/switch-plans', headers=analyst, json={
        'run_id': run_id, 'material_total': 1,
        'alternatives': [{'id': 'RA-P01-01', 'edges': ['折边']}]}).json()
    assert '不能与原做法相同' in same_edge['detail']


def test_draw_retry_and_version_guards(client, analyst, admin):
    plan, _ = make_plan(client, analyst, admin, material_total=2)
    plan_id = plan['id']
    switched = next(item for item in plan['items'] if item['switched'])
    kept = next(item for item in plan['items'] if not item['switched'])

    stale = client.post(f'/api/switch-plans/{plan_id}/draws', headers=analyst,
                        json={'seam_id': switched['id'], 'version': 99})
    assert stale.status_code == 409

    refused = client.post(f'/api/switch-plans/{plan_id}/draws', headers=analyst,
                          json={'seam_id': kept['id'], 'version': 1})
    assert refused.status_code == 409

    drawn = client.post(f'/api/switch-plans/{plan_id}/draws', headers=analyst,
                        json={'seam_id': switched['id'], 'version': 1})
    assert drawn.status_code == 201
    assert drawn.json()['edge_finish'] == switched['assigned_edge']
    assert drawn.json()['replayed'] is False

    replay = client.post(f'/api/switch-plans/{plan_id}/draws', headers=analyst,
                         json={'seam_id': switched['id'], 'version': 1})
    assert replay.status_code == 201
    assert replay.json()['id'] == drawn.json()['id']
    assert replay.json()['replayed'] is True
    detail = client.get(f'/api/switch-plans/{plan_id}', headers=analyst).json()
    assert detail['material_drawn'] == 1  # 重试不重复扣料


def test_inventory_replan_locks_drawn_and_suspends_overdraw(client, analyst, admin):
    plan, _ = make_plan(client, analyst, admin, material_total=2)
    plan_id = plan['id']
    switched = [item for item in plan['items'] if item['switched']]
    first, second = switched[0], switched[1]
    client.post(f'/api/switch-plans/{plan_id}/draws', headers=analyst,
                json={'seam_id': first['id'], 'version': 1})

    replanned = client.post(f'/api/switch-plans/{plan_id}/inventory', headers=analyst,
                            json={'material_total': 1})
    assert replanned.status_code == 200, replanned.text
    replanned = replanned.json()
    assert replanned['version'] == 2
    assert replanned['material_drawn'] == 1
    assert replanned['material_remaining'] == 0
    by_id = {item['id']: item for item in replanned['items']}
    # 已领料的缝位照单做，峰高照算；剩余预算为 0，其余不再改料。
    assert by_id[first['id']]['locked'] is True
    assert by_id[first['id']]['assigned_edge'] == first['assigned_edge']
    assert by_id[second['id']]['switched'] is False

    stale = client.post(f'/api/switch-plans/{plan_id}/draws', headers=analyst,
                        json={'seam_id': second['id'], 'version': 1})
    assert stale.status_code == 409  # 失效的改法领不到料

    overdrawn = client.post(f'/api/switch-plans/{plan_id}/inventory', headers=analyst,
                            json={'material_total': 0}).json()
    assert overdrawn['suspended'] is True  # 超领的料先停发
    blocked = client.post(f'/api/switch-plans/{plan_id}/draws', headers=analyst,
                          json={'seam_id': second['id'], 'version': 3})
    assert blocked.status_code == 409

    restored = client.post(f'/api/switch-plans/{plan_id}/inventory', headers=analyst,
                           json={'material_total': 3}).json()
    assert restored['suspended'] is False
    assert restored['material_remaining'] == 2
    assert restored['summary']['本次可用辅料'] == 2


def test_concurrent_draws_deduct_once(client, analyst, admin):
    plan, _ = make_plan(client, analyst, admin, material_total=2)
    plan_id = plan['id']
    seam_id = next(item['id'] for item in plan['items'] if item['switched'])

    def draw():
        with TestClient(app) as local:
            return local.post(f'/api/switch-plans/{plan_id}/draws', headers=analyst,
                              json={'seam_id': seam_id, 'version': 1}).json()

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: draw(), range(4)))
    assert {result['id'] for result in results} == {results[0]['id']}
    detail = client.get(f'/api/switch-plans/{plan_id}', headers=analyst).json()
    assert detail['material_drawn'] == 1


def test_roles(client, analyst, admin, viewer):
    plan, _ = make_plan(client, analyst, admin, material_total=1)
    plan_id = plan['id']
    assert client.get(f'/api/switch-plans/{plan_id}', headers=viewer).status_code == 200
    assert client.get('/api/switch-plans', headers=viewer).status_code == 200
    forbidden = client.post('/api/switch-plans', headers=viewer,
                            json={'run_id': plan['run_id'], 'material_total': 1, 'alternatives': []})
    assert forbidden.status_code == 403
    blocked = client.post(f'/api/switch-plans/{plan_id}/draws', headers=viewer,
                          json={'seam_id': 'RA-P01-01', 'version': 1})
    assert blocked.status_code == 403
    assert client.get(f'/api/switch-plans/{plan_id}').status_code == 401
