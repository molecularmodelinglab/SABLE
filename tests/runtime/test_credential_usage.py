"""Credential deletion and admission against the disposable PostgreSQL database."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import json
import os
import subprocess
import sys
from threading import Event
import time
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest

if os.getenv('SABLE_TEST_POSTGRES') != '1':
    pytest.skip('Requires isolated PostgreSQL test database', allow_module_level=True)

from cryptography.fernet import Fernet
from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from sable_runtime.contracts import Budget
from sable_runtime.database import engine_for
from sable_runtime.jobs import JobConflict, JobManager
from sable_runtime.service_config import load_services
from server.models.provider_credential import ProviderCredential
from server.models.provider_job import ProviderJob
from server.models.run import Run
from server.models.session import Session as AccountSession
from server.models.user import User
from server.services.campaign_credentials import SavedCredentials
from server.services.credential_service import credential_service
from server.services.credential_usage import credential_has_active_jobs
from test_jobs import runtime
from test_postgres_campaigns import storage


@pytest.fixture
def usage(storage, monkeypatch, tmp_path):
    ledger, alice, bob = storage
    monkeypatch.setenv('SABLE_DATA_ROOT', str(tmp_path))
    monkeypatch.setenv('PROVIDER_CREDENTIAL_MASTER_KEY', Fernet.generate_key().decode())
    from server.routers import provider_credentials as router
    audit = Mock()
    monkeypatch.setattr(router, '_audit', audit)
    factory = sessionmaker(bind=engine_for(ledger.path))
    key, other_key = uuid4(), uuid4()
    with factory() as db:
        for owner, credential_id in ((alice, key), (bob, other_key)):
            db.add(ProviderCredential(id=credential_id, user_id=UUID(owner), name='test key',
                                     provider='boltz_platform', status='active', key_hint='test',
                                     encrypted_secret=credential_service.encrypt('fixture-secret')))
            db.get(User, UUID(owner)).extra_metadata = {
                'boltz_settings': {'provider': 'platform', 'credential_id': str(credential_id)},
            }
        db.commit()
    return SimpleNamespace(ledger=ledger, factory=factory, alice=alice, bob=bob,
                           user=SimpleNamespace(id=UUID(alice), username='alice'),
                           key=key, other_key=other_key, router=router, audit=audit)


@pytest.fixture
def campaign(usage, runtime, tmp_path):
    config = tmp_path / 'services.json'
    config.write_text(json.dumps({'example': {'transport': 'sdk', 'credential_provider': 'boltz_platform'}}))
    services, credentials = load_services(config, credential_store=SavedCredentials(usage.factory, credential_service))
    usage.ledger.create_campaign('campaign', usage.alice, Budget(max_actions=3, max_units=3))
    usage.ledger.claim(runtime.action, usage.alice, 'credential-usage-test', 1, {})
    jobs = JobManager(usage.ledger, runtime.registry, services=services, credentials=credentials)
    skill = runtime.registry.get('remote', '1.0.0')
    return SimpleNamespace(jobs=jobs, action=runtime.action, skill=skill,
                           enqueue=lambda **kwargs: jobs.enqueue(runtime.action, skill, 'compute',
                                                                {'value': 2}, usage.alice, **kwargs))


def delete(usage, expected):
    with usage.factory() as db:
        if expected == 204:
            assert usage.router.delete_provider_credential(usage.key, usage.user, db).status_code == 204
        else:
            with pytest.raises(HTTPException) as error:
                usage.router.delete_provider_credential(usage.key, usage.user, db)
            assert error.value.status_code == expected
    with usage.factory() as db:
        assert (db.get(ProviderCredential, usage.key) is not None) == (expected != 204)
    assert usage.audit.call_count == (1 if expected == 204 else 0)


@pytest.mark.parametrize('status,remote_id,blocked', [
    ('queued', None, True), ('submitting', None, True), ('running', 'remote-job', True),
    ('cancelling', 'remote-job', True), ('unknown', None, True), ('unknown', 'remote-job', True),
    ('timed_out', 'remote-job', True), ('timed_out', None, False),
    ('succeeded', 'remote-job', False), ('partial', 'remote-job', False),
    ('failed', 'remote-job', False), ('cancelled', 'remote-job', False),
])
def test_campaign_job_states_protect_credentials(usage, campaign, status, remote_id, blocked):
    job = campaign.enqueue()['job_id']
    with usage.ledger.connect() as db:
        db.execute('UPDATE remote_jobs SET status=?,remote_id=? WHERE id=?', (status, remote_id, job))
    delete(usage, 409 if blocked else 204)
    with usage.ledger.connect() as db:
        assert db.execute('SELECT count(*) FROM remote_jobs WHERE id=?', (job,)).fetchone()[0] == 1


@pytest.mark.parametrize('mismatch', ['owner', 'credential', 'credential_suffix', 'provider', 'environment', 'unpinned'])
def test_campaign_usage_requires_exact_owner_provider_and_credential(usage, campaign, mismatch):
    job = campaign.enqueue()['job_id']
    with usage.ledger.connect() as db:
        if mismatch == 'owner':
            db.execute('UPDATE campaigns SET owner=? WHERE id=?', (usage.bob, 'campaign'))
        else:
            references = {
                'credential': f'saved:boltz_platform:{usage.other_key}:fingerprint',
                'credential_suffix': f'saved:boltz_platform:{usage.key}-different:fingerprint',
                'provider': f'saved:boltzXplatform:{usage.key}:fingerprint',
                'environment': 'example', 'unpinned': None,
            }
            db.execute('UPDATE remote_jobs SET credential_ref=? WHERE id=?', (references[mismatch], job))
    delete(usage, 204)


def test_usage_matches_credential_identity_after_key_replacement(usage, campaign):
    campaign.enqueue()
    with usage.factory() as db:
        db.get(ProviderCredential, usage.key).encrypted_secret = credential_service.encrypt('replacement-secret')
        db.commit()
    delete(usage, 409)


@pytest.mark.parametrize('status,blocked', [
    ('pending', True), ('running', True), ('succeeded', False), ('failed', False), ('stopped', False),
])
def test_legacy_job_protection_is_preserved(usage, status, blocked):
    with usage.factory() as db:
        session = AccountSession(user_id=usage.user.id, token=uuid4().hex,
                                 expires_at=datetime.now(timezone.utc) + timedelta(hours=1))
        db.add(session)
        db.flush()
        run = Run(id=uuid4().hex, user_id=usage.user.id, session_id=session.id,
                  status='running', prompt='test')
        db.add(run)
        db.flush()
        job = ProviderJob(run_id=run.id, user_id=usage.user.id, credential_id=usage.key,
                          provider='boltz_platform', execution_kind='library_screen',
                          provider_job_id=uuid4().hex, protein_scope_id='test',
                          request_fingerprint=uuid4().hex, status=status)
        db.add(job)
        db.commit()
        job_id = job.id
    delete(usage, 409 if blocked else 204)
    with usage.factory() as db:
        assert db.get(ProviderJob, job_id) is not None


def test_missing_or_foreign_credential_is_hidden_before_usage_checks(usage, monkeypatch):
    guard = Mock(side_effect=AssertionError('Unauthorized usage check'))
    monkeypatch.setattr(usage.router, 'credential_has_active_jobs', guard)
    for key in (usage.other_key, uuid4()):
        with usage.factory() as db, pytest.raises(HTTPException) as error:
            usage.router.delete_provider_credential(key, usage.user, db)
        assert error.value.status_code == 404
    guard.assert_not_called()
    usage.audit.assert_not_called()
    with usage.factory() as db:
        assert db.get(ProviderCredential, usage.other_key) is not None


def test_deletion_without_jobs_does_not_decrypt_credentials(usage, monkeypatch):
    monkeypatch.setattr(credential_service, 'decrypt', Mock(side_effect=AssertionError('Unexpected decryption')))
    delete(usage, 204)


def test_legacy_installation_without_campaign_table(usage):
    with usage.factory() as db:
        credential = credential_service.get_owned(db, usage.key, usage.user.id, for_update=True)
        # Transactional DDL is rolled back when this session closes.
        db.execute(text('ALTER TABLE sable_campaigns.remote_jobs RENAME TO test_hidden_remote_jobs'))
        assert not credential_has_active_jobs(db, credential)


def wait_for_lock(factory, pid):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        with factory() as db:
            blocked = db.execute(text("SELECT wait_event_type = 'Lock' FROM pg_stat_activity WHERE pid=:pid"),
                                 {'pid': pid}).scalar_one()
        if blocked:
            return
        time.sleep(0.02)
    raise AssertionError('Expected a PostgreSQL row-lock wait')


def test_committing_enqueue_blocks_concurrent_deletion(usage, campaign):
    started, state = Event(), {}

    def attempt_delete():
        with usage.factory() as db:
            state['pid'] = db.execute(text('SELECT pg_backend_pid()')).scalar_one()
            started.set()
            with pytest.raises(HTTPException) as error:
                usage.router.delete_provider_credential(usage.key, usage.user, db)
            return error.value.status_code

    with ThreadPoolExecutor(max_workers=1) as pool:
        with usage.ledger.connect() as connection:
            connection.begin_write()
            campaign.enqueue(connection=connection)
            future = pool.submit(attempt_delete)
            assert started.wait(5)
            wait_for_lock(usage.factory, state['pid'])
        assert future.result(timeout=5) == 409
    with usage.factory() as db:
        assert db.get(ProviderCredential, usage.key) is not None


def test_committing_deletion_rejects_concurrent_enqueue(usage, campaign, monkeypatch):
    connected, state = Event(), {}
    original_connect = usage.ledger.connect

    @contextmanager
    def marked_connect():
        with original_connect() as connection:
            state['pid'] = connection.execute('SELECT pg_backend_pid()').fetchone()[0]
            connected.set()
            yield connection

    monkeypatch.setattr(usage.ledger, 'connect', marked_connect)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with usage.factory() as db:
            credential_service.get_owned(db, usage.key, usage.user.id, for_update=True)
            future = pool.submit(campaign.enqueue)
            assert connected.wait(5)
            wait_for_lock(usage.factory, state['pid'])
            assert usage.router.delete_provider_credential(usage.key, usage.user, db).status_code == 204
        with pytest.raises(JobConflict, match='active owned provider credential'):
            future.result(timeout=5)
    with original_connect() as db:
        assert db.execute('SELECT count(*) FROM remote_jobs').fetchone()[0] == 0


def test_credential_routes_import_without_legacy_boltz_tools(tmp_path):
    script = '''
import importlib.abc
import sys
class BlockLegacyImports(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == 'server.services.provider_job_service' or fullname == 'tools' or fullname.startswith('tools.'):
            raise AssertionError('Legacy dependency imported: ' + fullname)
sys.meta_path.insert(0, BlockLegacyImports())
from server.routers.provider_credentials import router
assert any('DELETE' in route.methods for route in router.routes)
'''
    result = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True,
                            timeout=30, env={**os.environ, 'SABLE_DATA_ROOT': str(tmp_path)})
    assert result.returncode == 0, result.stdout + result.stderr
