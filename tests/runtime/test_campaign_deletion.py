"""Ownership and execution boundaries for permanent campaign deletion."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
import json
import time

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from types import SimpleNamespace
from test_agent import service, decision, ScriptedModel
from test_jobs import runtime as remote_fixture
from sable_runtime.campaigns import CampaignService
from sable_runtime.runner import CampaignRunner
from server.routers.agent_campaigns import make_router


def test_delete_removes_records_and_preserves_other_campaigns(service):
    campaign = service.create('alice', 'Delete me')['id']
    other = service.create('alice', 'Keep me')['id']
    service.artifacts.put(campaign, 'alice', 'input.smi', 'CCO')
    with pytest.raises(PermissionError):
        service.delete(campaign, 'bob')
    assert service.delete(campaign, 'alice')['deleted'] is True
    assert [item['id'] for item in service.list('alice')['items']] == [other]
    with pytest.raises(PermissionError):
        service.get(campaign, 'alice')
    with service.ledger.connect() as db:
        for table in ('remote_jobs', 'campaign_artifacts', 'events', 'actions'):
            assert db.execute(f'SELECT count(*) FROM {table} WHERE campaign=?', (campaign,)).fetchone()[0] == 0


@pytest.mark.parametrize('mode', ['running', 'step', 'paused'])
@pytest.mark.parametrize('busy', [False, True])
def test_delete_allows_started_and_busy_campaigns(service, mode, busy):
    campaign = service.create('alice', 'Work')['id']
    service.execution(campaign, 'alice', mode)
    with service.ledger.connect() as db:
        db.execute('UPDATE agent_campaigns SET busy=?,lease_until=? WHERE id=?', (int(busy), time.time()+300, campaign))
    assert service.delete(campaign, 'alice')['deleted']
    assert service.list('alice')['items'] == []


@pytest.mark.parametrize('status', ['queued', 'submitting', 'running', 'cancelling', 'unknown', 'timed_out'])
def test_delete_allows_outstanding_jobs_and_waiting_for_results(service, status):
    campaign = service.create('alice', 'Work')['id']
    service.execution(campaign, 'alice', 'running')
    with service.ledger.connect() as db:
        state = json.loads(db.execute('SELECT state FROM agent_campaigns WHERE id=?', (campaign,)).fetchone()[0])
        state['status'] = 'waiting_jobs'
        db.execute('UPDATE agent_campaigns SET state=? WHERE id=?', (json.dumps(state), campaign))
        db.execute('''INSERT INTO remote_jobs
            (id,campaign,action,skill_id,version,digest,name,payload,binding,status,created,updated,deadline,next_poll)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
            ('job', campaign, 'action', 'skill', '1', 'digest', 'job', '{}', 'binding', status, 0, 0, 0, 0))
    assert service.delete(campaign, 'alice')['deleted']
    with service.ledger.connect() as db:
        for table in ('remote_jobs', 'events', 'actions', 'campaign_artifacts'):
            assert db.execute(f'SELECT count(*) FROM {table} WHERE campaign=?', (campaign,)).fetchone()[0] == 0


def test_delete_endpoint_scopes_owner_and_allows_running_campaigns(service):
    app = FastAPI()
    app.include_router(make_router(lambda: SimpleNamespace(id='alice'), lambda: service))
    client = TestClient(app)
    other = service.create('bob', 'Private')['id']
    assert client.delete(f'/v2/campaigns/{other}').status_code == 404
    campaign = service.create('alice', 'Work')['id']
    service.execution(campaign, 'alice', 'running')
    assert client.delete(f'/v2/campaigns/{campaign}').json()['deleted'] is True
    assert client.delete(f'/v2/campaigns/{campaign}').status_code == 404
    assert service.get(other, 'bob')['id'] == other


@pytest.mark.parametrize('mode', ['running', 'step'])
def test_delete_during_model_call_discards_late_decision_and_releases_worker(service, mode):
    campaign = service.create('alice', 'Work')['id']
    service.execution(campaign, 'alice', mode)
    entered, release = Event(), Event()
    class Model:
        identity = 'test:delete'
        def decide(self, context):
            entered.set()
            assert release.wait(10)
            return decision('load_skill', skill_id='rdkit-descriptors')
    runner = CampaignRunner(service, Model)
    with ThreadPoolExecutor(max_workers=1) as workers:
        pending = workers.submit(runner.tick)
        try:
            assert entered.wait(5)
            assert service.snapshot(campaign, 'alice')['busy']
            assert service.delete(campaign, 'alice')['deleted']
        finally:
            release.set()
        assert pending.result(timeout=10) is False
    assert service.list('alice')['items'] == []
    with service.ledger.connect() as db:
        for table in ('events', 'actions', 'remote_jobs'):
            assert db.execute(f'SELECT count(*) FROM {table} WHERE campaign=?', (campaign,)).fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM execution_slots').fetchone()[0] == 0


@pytest.mark.parametrize('phase', ['submit', 'poll'])
@pytest.mark.parametrize('driver', ['scheduler', 'requested_jobs'])
def test_delete_during_remote_request_discards_response_without_resubmission(tmp_path, monkeypatch, phase, driver):
    remote = remote_fixture.__wrapped__(tmp_path)
    service = CampaignService(remote.ledger, remote.registry, {('remote', '1.0.0')}, services=remote.services)
    campaign = service.create('alice', 'Remote work')['id']
    model = ScriptedModel([decision('load_skill', skill_id='remote'),
        decision('execute_operation', skill_id='remote', operation_id='run', inputs={'value': 2})])
    for _ in range(2): service.advance(campaign, 'alice', model)
    service.execution(campaign, 'alice', 'running')
    job = service.jobs.list(campaign, 'alice')[0]
    if phase == 'poll':
        service.jobs.drive(campaign, job['id'], 'alice')
    with service.ledger.connect() as db:
        db.execute('UPDATE remote_jobs SET next_poll=0 WHERE id=?', (job['id'],))
    entered, release, calls = Event(), Event(), []
    def handler(*args):
        calls.append(phase)
        entered.set()
        assert release.wait(10)
        return {'remote_id': 'already-submitted'} if phase == 'submit' else {'status': 'succeeded', 'result': {'value': 2}}
    monkeypatch.setattr(service.registry, 'remote_handler', lambda *args: handler)
    runner = CampaignRunner(service, lambda: model)
    drive = runner.tick if driver == 'scheduler' else service.jobs.drive_due
    with ThreadPoolExecutor(max_workers=1) as workers:
        pending = workers.submit(drive)
        try:
            assert entered.wait(5)
            assert service.delete(campaign, 'alice')['deleted']
        finally:
            release.set()
        assert not pending.result(timeout=10)
    assert not drive()
    assert calls == [phase]
    with service.ledger.connect() as db:
        for table in ('remote_jobs', 'events', 'actions'):
            assert db.execute(f'SELECT count(*) FROM {table} WHERE campaign=?', (campaign,)).fetchone()[0] == 0
