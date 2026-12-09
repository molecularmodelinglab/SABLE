"""Real PostgreSQL ownership, recovery, and concurrent transaction checks."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from uuid import uuid4
import json
import os

import pytest

from sable_runtime.campaigns import CampaignConflict, CampaignService
from sable_runtime.contracts import Budget
from sable_runtime.executor import Executor
from sable_runtime.jobs import JobManager
from sable_runtime.ledger import Ledger, LedgerError
from sable_runtime.registry import SkillRegistry
from test_agent import ScriptedModel, decision
from test_jobs import runtime as remote_fixture

pytestmark = pytest.mark.skipif(os.getenv('SABLE_TEST_POSTGRES') != '1', reason='Requires isolated PostgreSQL test database')


@pytest.fixture
def storage():
    ledger = Ledger.configured()
    owners = [str(uuid4()), str(uuid4())]
    with ledger.connect() as db:
        assert db.execute('SELECT current_database()').fetchone()[0] == 'campaign_tests'
        db.execute('TRUNCATE campaigns CASCADE')
        for owner in owners:
            db.execute('''INSERT INTO public.users(id,email,username,auth_provider,is_active,is_verified,created_at,updated_at,extra_metadata)
                VALUES(?,?,?,'local',true,false,now(),now(),'{}')''', (owner, owner+'@example.test', owner))
    yield ledger, *owners
    with ledger.connect() as db:
        db.execute('TRUNCATE campaigns CASCADE')
        for owner in owners:
            db.execute('DELETE FROM public.users WHERE id=?', (owner,))


def service(ledger):
    registry = SkillRegistry()
    registry.install(Path(__file__).resolve().parents[2] / 'skills/dataset-summary')
    return CampaignService(ledger, registry, {('dataset-summary', '1.0.0')})


def test_imported_libraries_postgres_recovery_ownership_and_user_cascade(storage, tmp_path, monkeypatch):
    from sable_runtime.libraries import LibraryStore
    ledger, alice, bob = storage
    monkeypatch.setenv('SABLE_LIBRARY_DIR', str(tmp_path / 'libraries'))
    libraries = LibraryStore(ledger)
    raw = b'SMILES,ID\nCCO,Z1\nOCC,Z2\nCCN,Z3\n'
    identity = libraries.create(alice, 'Enamine export', 'enamine.csv', len(raw))['id']
    libraries.upload(identity, alice, 0, raw[:10])
    libraries.upload(identity, alice, 10, raw[10:])
    libraries.complete(identity, alice)
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: LibraryStore(Ledger.configured()).drive_one(), range(2)))
    assert outcomes.count(True) == 1
    saved = LibraryStore(Ledger.configured()).get(identity, alice)
    assert saved['status'] == 'ready' and saved['candidate_count'] == 2 and saved['duplicate_count'] == 1
    campaigns = service(ledger)
    campaign = campaigns.create(alice, 'Optimize the imported library', identity)
    reference = campaign['results']['imported-library']
    assert len(libraries.hydrate(reference, alice)['candidates']) == 2
    with pytest.raises(PermissionError):
        libraries.hydrate(reference, bob)
    with ledger.connect() as db:
        db.execute('DELETE FROM public.users WHERE id=?', (alice,))
        assert db.execute('SELECT count(*) FROM compound_libraries WHERE id=?', (identity,)).fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM library_pools WHERE id=?', (reference['pool_id'],)).fetchone()[0] == 0


def test_submission_rejection_diagnostics_persist_without_resubmission(storage, tmp_path, monkeypatch):
    from sable_runtime.diagnostics import DiagnosticError
    ledger, alice, bob = storage
    fixture = remote_fixture.__wrapped__(tmp_path)
    ledger.create_campaign('campaign', alice, Budget(max_actions=3, max_units=3))
    jobs = JobManager(ledger, fixture.registry, services=fixture.services, clock=lambda: fixture.clock[0])
    executor = Executor(fixture.registry, ledger, grants={alice: {('remote', '1.0.0', 'run')}}, jobs=jobs)
    receipt = executor.execute(fixture.action, owner=alice)
    calls = []
    def reject(*args):
        calls.append(1)
        raise DiagnosticError('HEALER API request failed', http_status=400, submission_rejected=True,
                              provider_error={'detail': "Unknown building block library: 'US_stock'"})
    monkeypatch.setattr(fixture.registry, 'remote_handler', lambda *args: reject)
    assert jobs.drive('campaign', receipt['job_id'], alice)['error'] == 'submission_rejected'
    resumed = JobManager(Ledger.configured(), fixture.registry, services=fixture.services)
    saved = resumed.drive('campaign', receipt['job_id'], alice)
    assert saved['status'] == 'failed' and saved['diagnostics']['http_status'] == 400
    assert len(calls) == 1
    assert any(e['kind'] == 'job_failed' and e['payload']['diagnostics'] == saved['diagnostics']
               for e in ledger.events('campaign', alice))
    with pytest.raises(PermissionError):
        resumed.list('campaign', bob)


def test_report_rejection_pause_persists_with_its_feedback(storage, monkeypatch):
    from sable_runtime.runner import CampaignRunner

    ledger, alice, _ = storage
    campaigns = service(ledger)
    created = campaigns.create(alice, 'Summarize observations')
    monkeypatch.setattr(campaigns.registry, 'completion_feedback',
                        lambda *args: {'error': 'report_needs_review', 'instruction': 'Review the recorded result.'})
    model = ScriptedModel([
        decision('load_skill', skill_id='dataset-summary'),
        decision('execute_operation', skill_id='dataset-summary', operation_id='summarize',
                 inputs={'values': [1, 2, 3], 'unit': 'count'}),
        *[decision('finish', summary='Mean is 2.', evidence=['turn-2']) for _ in range(3)],
    ])
    campaigns.execution(created['id'], alice, 'running')
    clock = [1000.0]
    runner = CampaignRunner(campaigns, lambda: model, clock=lambda: clock[0])
    for _ in range(6):
        runner.tick()
        clock[0] += 6
    state = service(Ledger(ledger.path)).snapshot(created['id'], alice)
    assert len(model.contexts) == 5 and state['turns'] == 5
    assert state['execution_mode'] == 'paused' and state['status'] == 'ready'
    assert not state['busy'] and state['report'] is None
    assert state['results']['turn-2']['mean'] == 2
    assert state['metrics']['tool_actions'] == 1
    events = ledger.events(created['id'], alice)
    assert [event['kind'] for event in events[-2:]] == ['report_rejected', 'campaign_paused']
    assert events[-2]['payload']['error'] == 'report_needs_review'
    assert events[-1]['payload']['reason'] == state['execution_error']


def test_campaign_roundtrip_and_owner_isolation(storage):
    ledger, alice, bob = storage
    campaigns = service(ledger)
    first = campaigns.create(alice, 'Summarize these observations')
    second = campaigns.create(alice, 'A second campaign')
    assert [row['id'] for row in campaigns.list(alice)['items']] == [second['id'], first['id']]
    assert campaigns.list(bob)['items'] == []
    artifact = campaigns.artifacts.put(first['id'], alice, 'data.txt', '1,2,3')
    with pytest.raises(PermissionError):
        campaigns.get(first['id'], bob)
    with pytest.raises(PermissionError):
        campaigns.artifacts.read(first['id'], bob, artifact['id'])
    with pytest.raises(PermissionError):
        ledger.events(first['id'], bob)
    model = ScriptedModel([
        decision('load_skill', skill_id='dataset-summary'),
        decision('execute_operation', skill_id='dataset-summary', operation_id='summarize', inputs={'values': [1, 2, 3], 'unit': 'count'}),
        decision('finish', summary='Mean is 2.', evidence=['turn-2']),
    ])
    for _ in range(3):
        state = service(Ledger(ledger.path)).advance(first['id'], alice, model)
    assert state['status'] == 'completed' and state['metrics']['tool_actions'] == 1
    assert state['results']['turn-2']['mean'] == 2
    assert campaigns.artifacts.list(first['id'], alice)[0]['id'] == artifact['id']
    record = campaigns.export(first['id'], alice)
    assert record['events']
    sequences = [event['sequence'] for event in record['events']]
    assert sequences == sorted(set(sequences))
    assert len(ledger.events(first['id'], alice, after=sequences[0])) == len(sequences)-1
    with ledger.connect() as db:
        db.execute('DELETE FROM public.users WHERE id=?', (alice,))
        assert db.execute('SELECT count(*) FROM campaigns').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM events').fetchone()[0] == 0
        assert db.execute('SELECT count(*) FROM campaign_artifacts').fetchone()[0] == 0


@pytest.mark.parametrize('job_status', [None, 'queued', 'running', 'unknown', 'timed_out'])
def test_permanent_campaign_deletion(storage, job_status):
    ledger, alice, bob = storage
    campaigns = service(ledger)
    campaign = campaigns.create(alice, 'Remove these results')['id']
    other = campaigns.create(bob, 'Keep these results')['id']
    campaigns.artifacts.put(campaign, alice, 'input.txt', '1,2,3')
    model = ScriptedModel([
        decision('load_skill', skill_id='dataset-summary'),
        decision('execute_operation', skill_id='dataset-summary', operation_id='summarize', inputs={'values': [1, 2, 3], 'unit': 'count'}),
    ])
    campaigns.advance(campaign, alice, model)
    campaigns.advance(campaign, alice, model)
    if job_status:
        campaigns.execution(campaign, alice, 'running')
        with ledger.connect() as db:
            state = json.loads(db.execute('SELECT state FROM agent_campaigns WHERE id=?', (campaign,)).fetchone()[0])
            state['status'] = 'waiting_jobs'
            db.execute('UPDATE agent_campaigns SET state=?,busy=1 WHERE id=?', (json.dumps(state), campaign))
            db.execute('''INSERT INTO remote_jobs
                (id,campaign,action,skill_id,version,digest,name,payload,binding,status,created,updated,deadline,next_poll)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                ('job', campaign, 'turn-2', 'example', '1', 'digest', 'job', '{}', 'binding', job_status, 0, 0, 0, 0))
    with pytest.raises(PermissionError):
        campaigns.delete(campaign, bob)
    campaigns.delete(campaign, alice)
    assert campaigns.list(alice)['items'] == []
    assert campaigns.get(other, bob)['id'] == other
    with ledger.connect() as db:
        for table in ('actions', 'events', 'remote_jobs', 'campaign_artifacts'):
            assert db.execute(f'SELECT count(*) FROM {table} WHERE campaign=?', (campaign,)).fetchone()[0] == 0


def test_concurrent_claims_cannot_overspend(storage):
    ledger, alice, _ = storage
    ledger.create_campaign('budget', alice, Budget(max_actions=1, max_units=1))
    def claim(index):
        try:
            ledger.claim(SimpleNamespace(campaign_id='budget', action_id=str(index)), alice, str(index), 1, {})
            return True
        except LedgerError:
            return False
    with ThreadPoolExecutor(max_workers=8) as workers:
        assert sum(workers.map(claim, range(8))) == 1
    with ledger.connect() as db:
        row = ledger.owned(db, 'budget', alice)
        assert row['used_actions'] == row['used_units'] == 1


def test_other_campaign_not_blocked_by_row_lock(storage):
    ledger, alice, bob = storage
    ledger.create_campaign('first', alice, Budget(max_actions=2, max_units=2))
    ledger.create_campaign('second', bob, Budget(max_actions=2, max_units=2))
    with ThreadPoolExecutor(max_workers=1) as workers:
        with ledger.connect() as db:
            db.begin_write()
            ledger.owned(db, 'first', alice)
            future = workers.submit(ledger.claim, SimpleNamespace(campaign_id='second', action_id='a'), bob, 'f', 1, {})
            assert future.result(timeout=5) is None


def test_agent_lease_blocks_duplicate_model_calls(storage):
    ledger, alice, _ = storage
    campaigns = service(ledger)
    state = campaigns.create(alice, 'Question')
    entered, release = Event(), Event()
    class Model:
        identity = 'test:blocking'
        def decide(self, context):
            entered.set()
            assert release.wait(10)
            return decision('ask_user', question='Which observations?')
    with ThreadPoolExecutor(max_workers=1) as workers:
        pending = workers.submit(campaigns.advance, state['id'], alice, Model())
        try:
            assert entered.wait(5)
            with pytest.raises(CampaignConflict):
                service(Ledger(ledger.path)).advance(state['id'], alice, Model())
        finally:
            release.set()
        assert pending.result(timeout=10)['status'] == 'awaiting_user'


def test_remote_jobs_resume_without_duplicate_submission(storage, tmp_path):
    ledger, alice, bob = storage
    fixture = remote_fixture.__wrapped__(tmp_path)
    ledger.create_campaign('campaign', alice, Budget(max_actions=3, max_units=3))
    jobs = JobManager(ledger, fixture.registry, services=fixture.services, clock=lambda: fixture.clock[0])
    executor = Executor(fixture.registry, ledger, grants={alice: {('remote', '1.0.0', 'run')}}, jobs=jobs)
    receipt = executor.execute(fixture.action, owner=alice)
    assert executor.execute(fixture.action, owner=alice) == receipt
    with pytest.raises(PermissionError):
        jobs.drive('campaign', receipt['job_id'], bob)
    assert jobs.drive_due()[0]['status'] == 'running'
    fixture.clock[0] += 2
    resumed = JobManager(Ledger(ledger.path), fixture.registry, services=fixture.services, clock=lambda: fixture.clock[0])
    assert resumed.drive_due()[0]['status'] == 'succeeded'
    assert resumed.list('campaign', alice)[0]['result'] == {'value': 2}
    assert len([e for e in ledger.events('campaign', alice) if e['kind'] == 'job_submit_started']) == 1


def test_foreign_key_and_transaction_rollback(storage):
    ledger, alice, _ = storage
    with pytest.raises(Exception):
        ledger.create_campaign('orphan', str(uuid4()), Budget(max_actions=1, max_units=1))
    ledger.create_campaign('valid', alice, Budget(max_actions=1, max_units=1))
    with pytest.raises(RuntimeError):
        with ledger.connect() as db:
            db.begin_write()
            ledger.owned(db, 'valid', alice)
            db.execute('UPDATE campaigns SET used_actions=1 WHERE id=?', ('valid',))
            ledger.event(db, 'valid', 'a', 'test', {})
            raise RuntimeError('rollback')
    with ledger.connect() as db:
        assert ledger.owned(db, 'valid', alice)['used_actions'] == 0
    assert ledger.events('valid', alice) == []


def test_background_execution_intent_and_concurrent_runners(storage):
    from sable_runtime.runner import CampaignRunner
    ledger, alice, bob = storage
    campaigns = service(ledger)
    state = campaigns.create(alice, 'Summarize observations')
    model = ScriptedModel([decision('load_skill', skill_id='dataset-summary'), decision('ask_user', question='Which values?')])
    runner = CampaignRunner(campaigns, lambda:model)
    runner.tick()
    assert campaigns.get(state['id'], alice)['turns'] == 0
    with pytest.raises(PermissionError):
        campaigns.execution(state['id'], bob, 'running')
    campaigns.execution(state['id'], alice, 'running')
    with ThreadPoolExecutor(max_workers=2) as workers:
        list(workers.map(lambda _: runner.tick(), range(2)))
    assert len(model.contexts) == 1
    campaigns.execution(state['id'], alice, 'paused')
    runner.tick()
    assert len(model.contexts) == 1
    campaigns.execution(state['id'], alice, 'running')
    runner.tick()
    assert campaigns.get(state['id'], alice)['status'] == 'awaiting_user'


def test_disabled_account_is_not_scheduled(storage):
    from sable_runtime.runner import CampaignRunner
    ledger, alice, _ = storage
    campaigns = service(ledger)
    state = campaigns.create(alice, 'Analyze')
    campaigns.execution(state['id'], alice, 'running')
    with ledger.connect() as db:
        db.execute('UPDATE public.users SET is_active=false WHERE id=?', (alice,))
    CampaignRunner(campaigns, lambda: pytest.fail('Disabled account must not incur model usage')).tick()
    assert campaigns.get(state['id'], alice)['turns'] == 0


def test_independent_jobs_share_one_committed_action(storage, remote_fixture):
    ledger, alice, _ = storage
    fixture = remote_fixture
    ledger.create_campaign('batch', alice, Budget(max_actions=3, max_units=3))
    manager = JobManager(ledger, fixture.registry, services=fixture.services, clock=lambda:fixture.clock[0])
    action = fixture.action.model_copy(update={'campaign_id':'batch'})
    skill = fixture.registry.get('remote','1.0.0')
    ledger.claim(action, alice, 'batch-fingerprint', 1, {})
    receipt = manager.enqueue_many(action, skill, 'compute', [{'value':1}, {'value':2}, {'value':3}], alice)
    assert len(receipt['jobs']) == 3
    assert manager.enqueue_many(action, skill, 'compute', [{'value':1}, {'value':2}, {'value':3}], alice) == receipt
    assert manager.drive_due() == []
    ledger.finish(action, alice, 'succeeded', receipt)
    assert len(manager.drive_due()) == 3
    fixture.clock[0] += 2
    assert len(manager.drive_due()) == 3
    from sable_runtime.job_results import resolved_job_results
    result = resolved_job_results(manager.list('batch', alice))[action.action_id]
    assert sorted(item['value'] for item in result['results']) == [1,2,3]


def test_status_reads_do_not_wait_for_campaign_write_lock(storage):
    ledger, alice, _ = storage
    campaigns = service(ledger)
    state = campaigns.create(alice, 'Read status')
    revision = campaigns.revision(state['id'],alice)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with ledger.connect() as db:
            db.begin_write()
            ledger.owned(db,state['id'],alice)
            assert pool.submit(campaigns.snapshot,state['id'],alice).result(timeout=3)['id'] == state['id']
            assert pool.submit(campaigns.revision,state['id'],alice).result(timeout=3) == revision


def test_shared_slots_expire_and_provider_capacity_is_atomic(storage, remote_fixture, monkeypatch):
    from sable_runtime.scheduling import ExecutionSlots
    ledger, alice, bob = storage
    first, second = ExecutionSlots(ledger), ExecutionSlots(Ledger(ledger.path))
    with first.acquire('owner:'+alice) as acquired:
        assert acquired
        with second.acquire('owner:'+alice) as duplicate:
            assert not duplicate
        with second.acquire('owner:'+bob) as independent:
            assert independent
    with ledger.connect() as db:
        db.execute('INSERT INTO execution_slots(resource,slot,token,expires) VALUES(?,?,?,?)',('expired',0,'old',0))
    with second.acquire('expired') as recovered:
        assert recovered
    fixture = remote_fixture
    monkeypatch.setenv('SABLE_PROVIDER_JOB_LIMITS','{"remote":1}')
    manager = JobManager(ledger,fixture.registry,services=fixture.services,clock=lambda:fixture.clock[0])
    ids = []
    for name, owner in [('first',alice),('second',bob)]:
        ledger.create_campaign(name,owner,Budget(max_actions=3,max_units=3))
        action = fixture.action.model_copy(update={'campaign_id':name})
        executor = Executor(fixture.registry,ledger,grants={owner:{('remote','1.0.0','run')}},jobs=manager)
        ids.append((name,executor.execute(action,owner=owner)['job_id'],owner))
    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(lambda args: manager.drive(*args)['status'],ids))
    assert sorted(statuses) == ['queued','running']
