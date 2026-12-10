"""Recent completion feedback stays visible and repeated refusals pause work."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from sable_runtime.campaigns import compact, compact_history
from sable_runtime.runner import CampaignRunner
from test_agent import service, ScriptedModel, decision


@pytest.mark.parametrize('length', [16, 17, 80])
def test_history_keeps_user_constraints_and_latest_feedback(length):
    history = [{'role': 'assistant', 'result': {'step': index}} for index in range(length)]
    history[0] = {'role': 'user', 'content': 'Optimize this starting molecule'}
    history[2] = {'role': 'user', 'content': 'Keep the stereochemistry and requested objectives'}
    history[-1]['result'] = {'error': 'ranking_required', 'measurement_action_ids': ['latest-measurement']}
    original = deepcopy(history)
    context = compact_history(history)
    entries = context['items'] if isinstance(context, dict) else context
    assert history == original
    assert entries[0] == history[0]
    assert history[2] in entries
    assert entries[-1] == history[-1]
    if length > 16:
        assert context['total_count'] == length
        assert len(entries) <= 18
    # Bulk scientific arrays still use the existing preview behavior.
    assert compact(list(range(30)))['items'] == list(range(16))


@pytest.fixture
def report_campaign(service):
    service.registry.install(Path(__file__).resolve().parents[2] / 'skills/baybe')
    service.allowed |= frozenset({('baybe', '1.4.0')})
    service.discovery_allowed = service.allowed
    created = service.create('alice', 'Optimize a candidate library')
    targets = [{'name': 'qed', 'mode': 'MAX', 'bounds': [0, 1]}]
    measurement = {'library_action_id': 'library', 'observations': [{
        'candidate_id': 'a', 'canonical_smiles': 'CCO', 'method': 'RDKit',
        'method_version': 'fixture', 'source': 'computed',
        'values': [{'property': 'qed', 'unit': 'dimensionless', 'value': 0.4}],
    }]}
    results = {
        'library': {'kind': 'candidate_library', 'candidates': [{'id': 'a', 'smiles': 'CCO'}],
                    'constraints': {'scaffold_smarts': None, 'property_filters': []}},
        'recommendation': {'kind': 'recommendation', 'library_action_id': 'library',
                           'specification': {'targets': targets, 'strategy': 'single'}},
        'earlier-measurement': measurement,
        'old-ranking': {'kind': 'optimization_report', 'library_action_id': 'library',
                        'measurement_action_ids': ['earlier-measurement']},
        'later-measurement': deepcopy(measurement),
    }
    for name, output in results.items():
        action = SimpleNamespace(campaign_id=created['id'], action_id=name)
        service.ledger.claim(action, 'alice', name, 1, {})
        service.ledger.finish(action, 'alice', 'succeeded', output)
    with service.ledger.connect() as db:
        state = json.loads(db.execute('SELECT state FROM agent_campaigns WHERE id=?', (created['id'],)).fetchone()[0])
        state['results'] = results
        state['loaded']['baybe'] = service.registry.describe('baybe', '1.4.0', service.allowed)
        for _ in range(17):
            state['history'].append({'role': 'assistant',
                                     'decision': decision('load_skill', skill_id='baybe').model_dump(),
                                     'result': {'guidance_loaded': True}})
        state['turns'] = 17
        db.execute('UPDATE agent_campaigns SET state=? WHERE id=?', (json.dumps(state), created['id']))
    return SimpleNamespace(service=service, id=created['id'], targets=targets)


def stale_report():
    return decision('finish', summary='Recorded results', evidence=['old-ranking'])


def test_long_campaign_can_read_feedback_rank_latest_measurements_and_finish(report_campaign):
    run = report_campaign
    state = run.service.advance(run.id, 'alice', ScriptedModel([stale_report()]))
    assert state['status'] == 'ready' and state['report'] is None

    class ReviewModel:
        identity = 'test:scripted'

        def decide(self, context):
            latest = context['history']['items'][-1]
            result = latest['result']
            if latest['decision']['name'] == 'finish':
                assert result['error'] == 'ranking_required'
                assert result['measurement_action_ids'] == ['earlier-measurement', 'later-measurement']
                return decision('execute_operation', skill_id='baybe', operation_id='rank', inputs={
                    'library_action_id': 'library', 'measurement_action_ids': result['measurement_action_ids'],
                    'targets': run.targets, 'strategy': 'single',
                })
            assert result['output']['kind'] == 'optimization_report'
            return decision('finish', summary='Ranked all recorded measurements', evidence=[result['action_id']])

    for _ in range(2):
        state = run.service.advance(run.id, 'alice', ReviewModel())
    assert state['status'] == 'completed'
    assert state['report']['evidence'] == ['turn-19']
    assert state['results']['turn-19']['measurement_action_ids'] == ['earlier-measurement', 'later-measurement']
    events = run.service.ledger.events(run.id, 'alice')
    rejected = [event for event in events if event['kind'] == 'report_rejected']
    assert len(rejected) == 1 and rejected[0]['payload']['error'] == 'ranking_required'


def test_three_identical_report_rejections_pause_without_more_model_calls(report_campaign):
    run = report_campaign
    before = run.service.execution(run.id, 'alice', 'running')
    model = ScriptedModel([stale_report() for _ in range(3)])
    clock = [1000.0]
    runner = CampaignRunner(run.service, lambda: model, clock=lambda: clock[0])
    for _ in range(5):
        runner.tick()
        clock[0] += 6
    state = run.service.get(run.id, 'alice')
    assert len(model.contexts) == 3
    assert state['turns'] == before['turns'] + 3
    assert state['status'] == 'ready' and state['report'] is None and not state['busy']
    assert state['execution_mode'] == 'paused'
    assert 'Report validation failed repeatedly' in state['execution_error']
    assert state['metrics']['tool_actions'] == before['metrics']['tool_actions']
    assert state['metrics']['operation_units'] == before['metrics']['operation_units']
    assert state['results'] == before['results']
    events = run.service.ledger.events(run.id, 'alice')
    assert len([event for event in events if event['kind'] == 'report_rejected']) == 3
    assert events[-1]['kind'] == 'campaign_paused'
    assert events[-1]['payload']['source'] == 'report_validation'


def test_an_intervening_action_resets_consecutive_report_rejections(report_campaign):
    run = report_campaign
    run.service.execution(run.id, 'alice', 'running')
    model = ScriptedModel([stale_report(), stale_report(),
                           decision('load_skill', skill_id='baybe'), stale_report()])
    clock = [1000.0]
    runner = CampaignRunner(run.service, lambda: model, clock=lambda: clock[0])
    for _ in range(4):
        runner.tick()
        clock[0] += 6
    state = run.service.get(run.id, 'alice')
    assert len(model.contexts) == 4
    assert state['execution_mode'] == 'running' and state['report'] is None
