"""Resolve deployment endpoint references without leaking credentials."""
import json
from pathlib import Path

import pytest
from sable_runtime.service_config import load_services


def test_endpoint_and_credential_environment_references(tmp_path, monkeypatch):
    path = tmp_path / 'bindings.json'
    path.write_text(json.dumps({'example': {'endpoint_env': 'SERVICE_URL', 'credential_env': 'SERVICE_TOKEN'}}))
    monkeypatch.setenv('SERVICE_URL', 'https://example.invalid/api/')
    monkeypatch.setenv('SERVICE_TOKEN', 'private-token')
    bindings, credentials = load_services(path)
    assert bindings['example'].endpoint == 'https://example.invalid/api'
    assert credentials('alice', bindings['example'].credential).get_secret_value() == 'private-token'
    assert 'private-token' not in repr(bindings)
    monkeypatch.setenv('SERVICE_URL', 'https://other.invalid')
    assert load_services(path)[0]['example'].endpoint == 'https://other.invalid'


@pytest.mark.parametrize('config,value', [
    ({'endpoint_env': 'SERVICE_URL'}, None),
    ({'endpoint_env': 'SERVICE_URL'}, ''),
    ({'endpoint_env': 'SERVICE_URL'}, '  '),
    ({'endpoint_env': 'SERVICE_URL'}, 'file:///tmp/service'),
    ({'endpoint_env': 'SERVICE_URL'}, 'https://user:private-token@example.invalid'),
    ({'endpoint_env': 'SERVICE_URL'}, 'https://example.invalid?token=private-token'),
    ({'endpoint_env': 'SERVICE_URL'}, 'https://example.invalid/#private-token'),
    ({'endpoint_env': '${SERVICE_URL}'}, 'https://example.invalid'),
    ({'endpoint_env': None}, 'https://example.invalid'),
    ({'endpoint_env': 'SERVICE_URL', 'endpoint': 'https://fallback.invalid'}, None),
    ({}, None),
    ({'endpoint': None}, None),
])
def test_invalid_or_ambiguous_endpoint_configuration_fails(tmp_path, monkeypatch, config, value):
    path = tmp_path / 'bindings.json'
    path.write_text(json.dumps({'example': config}))
    monkeypatch.delenv('SERVICE_URL', raising=False)
    if value is not None:
        monkeypatch.setenv('SERVICE_URL', value)
    with pytest.raises(ValueError) as error:
        load_services(path)
    assert 'private-token' not in str(error.value)


def test_literal_endpoints_remain_supported(tmp_path):
    path = tmp_path / 'bindings.json'
    path.write_text(json.dumps({'example': {'endpoint': 'https://example.invalid/'}}))
    assert load_services(path)[0]['example'].endpoint == 'https://example.invalid'


@pytest.mark.parametrize('authentication', ['anonymous', 'environment', 'missing'])
def test_openfe_default_needs_no_token_but_explicit_authentication_remains_required(tmp_path, monkeypatch, authentication):
    import httpx
    from sable_runtime.contracts import Action, Budget
    from sable_runtime.jobs import JobManager, JobConflict
    from sable_runtime.ledger import Ledger
    from sable_runtime.registry import SkillRegistry
    from test_openfe_boltz import PACKAGE, prepare, load

    example = Path(__file__).resolve().parents[2] / 'config/service_bindings.example.json'
    config = json.loads(example.read_text())['openfe']
    monkeypatch.setenv('OPENFE_BASE_URL', 'https://openfe.invalid')
    monkeypatch.delenv('OPENFE_API_TOKEN', raising=False)
    if authentication != 'anonymous':
        config['credential_env'] = 'OPENFE_API_TOKEN'
    if authentication == 'environment':
        monkeypatch.setenv('OPENFE_API_TOKEN', 'private-openfe-token')
    path = tmp_path / 'services.json'
    path.write_text(json.dumps({'openfe': config}))
    services, credentials = load_services(path)
    registry = SkillRegistry()
    registry.install(PACKAGE)
    skill = next(iter(registry._skills.values()))
    ledger = Ledger(tmp_path / 'openfe-auth.sqlite')
    ledger.create_campaign('owned', 'alice', Budget(max_actions=1, max_units=1))
    jobs = JobManager(ledger, registry, services=services, credentials=credentials)
    inputs, context, _ = prepare()
    load('operations').create_from_boltz(inputs, context)
    payload = context.submit_job.call_args.args[1]
    action = Action(campaign_id='owned', action_id='create-from-boltz', skill_id='openfe',
        skill_version=skill.manifest.version, skill_digest=skill.digest,
        operation_id='create_from_boltz', inputs=inputs)
    requests = []
    def respond(transport, request):
        requests.append(request)
        return httpx.Response(200, json={'name': payload['campaign_name'], 'protocol': payload['protocol']})
    monkeypatch.setattr(httpx.HTTPTransport, 'handle_request', respond)
    if authentication == 'missing':
        with pytest.raises(JobConflict, match='deployment credential') as error:
            jobs.enqueue(action, skill, 'create', payload, 'alice')
        assert 'account' not in str(error.value).lower()
        assert jobs.list('owned', 'alice') == []
        assert requests == []
        return
    ledger.claim(action, 'alice', 'fixture', 1, {})
    receipt = jobs.enqueue(action, skill, 'create', payload, 'alice')
    ledger.finish(action, 'alice', 'succeeded', receipt)
    result = jobs.drive('owned', receipt['job_id'], 'alice')
    assert result['status'] == 'succeeded'
    assert len(requests) == 1 and requests[0].method == 'POST'
    expected = 'Bearer private-openfe-token' if authentication == 'environment' else None
    assert requests[0].headers.get('Authorization') == expected
    assert 'private-openfe-token' not in json.dumps(ledger.events('owned', 'alice'))
