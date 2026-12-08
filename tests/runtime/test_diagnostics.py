"""Durable failure details, credential redaction and conservative retry behavior."""
import json
import time
from types import SimpleNamespace

from pydantic import SecretStr
import pytest
import requests

from sable_runtime.contracts import LocalWorker
from sable_runtime.diagnostics import DiagnosticError, capture_error, http_error
from sable_runtime.executor import ExecutionError, ServiceBinding
from sable_runtime.jobs import JobConflict, JobManager
from sable_runtime.local_worker import run_snapshot
from test_jobs import runtime, enqueue
from test_agent import service


def test_chained_provider_error_is_redacted_without_echoed_inputs(monkeypatch, caplog):
    monkeypatch.setenv('OPENAI_API_KEY', 'environment-secret-123')
    try:
        try:
            raise requests.ReadTimeout('Bearer header-secret at https://user:pass@example.test/api?token=query-secret')
        except requests.ReadTimeout as cause:
            raise DiagnosticError('provider failed: environment-secret-123', http_status=400,
                provider_error={'detail': [{'loc': ['body', 'bb_source'], 'msg': 'bad library owner-secret',
                                            'type': 'value_error', 'input': 'unredacted-input-secret'}]}) from cause
    except DiagnosticError as error:
        result = capture_error(error, phase='submit', secrets=(SecretStr('owner-secret'),))
    serialized = json.dumps(result) + caplog.text
    for value in ('environment-secret-123', 'header-secret', 'query-secret', 'user:pass', 'owner-secret', 'unredacted-input-secret'):
        assert value not in serialized
    assert result['http_status'] == 400 and result['phase'] == 'submit'
    assert result['provider_error']['detail'][0]['loc'] == ['body', 'bb_source']
    assert result['causes'][0]['exception_type'] == 'ReadTimeout'
    assert result['traceback'] and all('locals' not in frame for frame in result['traceback'])


def test_rejected_submission_is_durable_and_never_retried(runtime, monkeypatch):
    r = runtime
    r.services['example'] = ServiceBinding('https://example.invalid', credential='example-token')
    r.jobs.services = r.services
    r.jobs.credentials = lambda owner, reference: SecretStr('owned-provider-secret')
    job = enqueue(r)
    calls = []
    def reject(payload, context):
        calls.append(1)
        raise DiagnosticError('HEALER API request failed', http_status=400, submission_rejected=True,
                              provider_error={'detail': "Unknown building block library: 'US_stock'"})
    monkeypatch.setattr(r.registry, 'remote_handler', lambda *args: reject)
    failed = r.jobs.drive('campaign', job, 'alice')
    assert failed['status'] == 'failed' and failed['error'] == 'submission_rejected'
    assert failed['remote_id'] is None
    resumed = JobManager(r.ledger, r.registry, services=r.services)
    recorded = resumed.list('campaign', 'alice')[0]
    assert recorded['diagnostics']['http_status'] == 400
    assert 'US_stock' in recorded['diagnostics']['provider_error']['detail']
    assert resumed.drive('campaign', job, 'alice')['status'] == 'failed'
    assert len(calls) == 1
    event = next(e for e in r.ledger.events('campaign', 'alice') if e['kind'] == 'job_failed')
    assert event['payload']['diagnostics'] == recorded['diagnostics']
    with pytest.raises(PermissionError):
        resumed.list('campaign', 'bob')


def test_timeout_retains_cause_and_stays_uncertain(runtime, monkeypatch):
    r = runtime
    job = enqueue(r)
    def timeout(payload, context):
        try:
            raise requests.ReadTimeout('Provider did not return a submission response')
        except requests.ReadTimeout as cause:
            raise DiagnosticError('HEALER API request failed') from cause
    monkeypatch.setattr(r.registry, 'remote_handler', lambda *args: timeout)
    unknown = r.jobs.drive('campaign', job, 'alice')
    assert unknown['status'] == 'unknown' and unknown['error'] == 'submission_outcome_unknown'
    assert unknown['diagnostics']['causes'][0]['exception_type'] == 'ReadTimeout'
    with pytest.raises(JobConflict, match='reconciliation'):
        r.jobs.drive('campaign', job, 'alice')


def test_deferred_job_keeps_configuration_error(runtime):
    r = runtime
    job = enqueue(r)
    r.jobs.services['example'] = ServiceBinding('https://changed.invalid')
    assert r.jobs.drive_due()[0]['status'] == 'configuration_or_concurrency_conflict'
    recorded = r.jobs.list('campaign', 'alice')[0]
    assert recorded['id'] == job and recorded['status'] == 'queued'
    assert recorded['diagnostics']['message'] == 'Job service endpoint has changed'
    event = next(e for e in r.ledger.events('campaign', 'alice') if e['kind'] == 'job_deferred')
    assert event['payload']['diagnostics'] == recorded['diagnostics']


def test_error_records_are_bounded_even_with_large_unicode_causes():
    try:
        try:
            raise ValueError('\U0001f438' * 50000)
        except ValueError as cause:
            raise DiagnosticError('\U0001f438' * 50000,
                provider_error={'detail':['\U0001f438' * 50000] * 20}) from cause
    except DiagnosticError as error:
        result = capture_error(error, phase='operation')
    assert len(json.dumps(result)) <= 24000
    assert result['truncated'] is True
    assert result['exception_type'] == 'DiagnosticError'


def test_plain_text_error_is_redacted_before_it_is_truncated():
    secret = 'owned-credential-crossing-text-boundary'
    response = SimpleNamespace(status_code=503, headers={})
    body = ('x' * 1490 + secret).encode()
    error = http_error('Provider request failed', response, lambda: iter([body]),
                       deadline=time.monotonic()+10)
    result = capture_error(error, phase='poll', secrets=(SecretStr(secret),))
    text = result['provider_error']['message']
    assert 'owned-' not in text
    assert '[REDACTED]' in text
    assert result['http_status'] == 503


def test_tool_failure_details_survive_in_failed_action(runtime, monkeypatch):
    r = runtime
    def fail(inputs, context):
        raise ValueError('Configured stock is unavailable')
    monkeypatch.setattr(r.registry, 'handler', lambda *args: fail)
    with pytest.raises(ExecutionError) as error:
        r.executor.execute(r.action, owner='alice')
    with r.ledger.connect() as db:
        result = json.loads(db.execute('SELECT result FROM actions WHERE campaign=? AND id=?', ('campaign', 'one')).fetchone()['result'])
    assert result['error'] == 'operation_failed'
    assert result['diagnostics']['message'] == 'Configured stock is unavailable'
    assert error.value.diagnostics == result['diagnostics']
    event = next(e for e in r.ledger.events('campaign', 'alice') if e['kind'] == 'action_failed')
    assert event['payload']['diagnostics'] == result['diagnostics']


def test_poll_failure_remains_in_history_after_success(runtime, monkeypatch):
    r = runtime
    job = enqueue(r)
    r.jobs.drive('campaign', job, 'alice')
    original = r.registry.remote_handler
    def unavailable(*args):
        raise DiagnosticError('HEALER API request failed', http_status=503,
                              provider_error={'detail': 'Service warming up'})
    monkeypatch.setattr(r.registry, 'remote_handler', lambda *args: unavailable)
    r.clock[0] += 2
    failed_poll = r.jobs.drive('campaign', job, 'alice')
    assert failed_poll['status'] == 'running'
    assert failed_poll['diagnostics']['phase'] == 'poll'
    assert failed_poll['diagnostics']['http_status'] == 503
    monkeypatch.setattr(r.registry, 'remote_handler', original)
    r.clock[0] += 2
    assert r.jobs.drive('campaign', job, 'alice')['status'] == 'succeeded'
    assert any(e['payload'].get('diagnostics', {}).get('http_status') == 503
               for e in r.ledger.events('campaign', 'alice') if e['payload'].get('diagnostics'))


def test_model_failure_is_saved_in_campaign_and_activity(service, monkeypatch):
    monkeypatch.setenv('OPENAI_API_KEY', 'model-secret-value')
    state = service.create('alice', 'Calculate descriptors')
    def fail(context):
        raise DiagnosticError('Model request failed', http_status=401,
                              provider_error={'error': {'code': 'invalid_api_key', 'message': 'Invalid model-secret-value'}})
    result = service.advance(state['id'], 'alice', SimpleNamespace(identity='test:failure', decide=fail))
    assert result['status'] == 'failed' and result['error'] == 'agent_step_failed'
    saved = service.get(state['id'], 'alice')['diagnostics']
    assert saved['http_status'] == 401 and saved['phase'] == 'agent_step'
    assert 'model-secret-value' not in json.dumps(saved)
    event = next(e for e in service.ledger.events(state['id'], 'alice') if e['kind'] == 'agent_step_failed')
    assert event['payload']['diagnostics'] == saved


def test_local_worker_preserves_the_original_exception():
    code = b"def run(payload):\n    raise ValueError('Invalid SiteHEALER property range')\n"
    with pytest.raises(DiagnosticError) as failure:
        run_snapshot(LocalWorker(file='worker.py', handler='run'), code, {})
    record = capture_error(failure.value, phase='operation')
    assert record['details']['exception_type'] == 'ValueError'
    assert record['details']['message'] == 'Invalid SiteHEALER property range'
    assert record['details']['traceback'][-1]['file'] == '<skill:worker.py>'
