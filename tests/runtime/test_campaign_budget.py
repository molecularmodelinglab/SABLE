"""Model-facing balances agree with durable usage and operation admission."""
import json
from pathlib import Path
import shutil

import pytest

from sable_runtime.campaigns import CampaignService
from sable_runtime.ledger import Ledger
from sable_runtime.registry import SkillRegistry
from test_agent import ScriptedModel, decision


def make_service(tmp_path, units):
    source = Path(__file__).resolve().parents[2] / 'skills' / 'rdkit-descriptors'
    package = tmp_path / 'descriptors'
    shutil.copytree(source, package, ignore=shutil.ignore_patterns('__pycache__'))
    manifest = json.loads((package / 'manifest.json').read_text())
    # Vary the declared cost of a real batched operation without changing live skills.
    manifest['operations'][0]['budget_units'] = units
    (package / 'manifest.json').write_text(json.dumps(manifest))
    registry = SkillRegistry()
    registry.install(package)
    return CampaignService(Ledger(tmp_path / 'budget.sqlite'), registry, registry.available())


def calculate_batch():
    return decision('execute_operation', skill_id='rdkit-descriptors', operation_id='calculate',
                    inputs={'smiles': ['C' * size for size in range(1, 11)],
                            'properties': ['tpsa', 'qed']})


@pytest.mark.parametrize('units', [1, 2])
def test_used_action_and_units_are_not_reported_as_remaining(tmp_path, units):
    service = make_service(tmp_path, units)
    state = service.create('alice', 'Evaluate a batch of ten molecules')
    model = ScriptedModel([
        decision('load_skill', skill_id='rdkit-descriptors'), calculate_batch(),
        *[decision('load_skill', skill_id='rdkit-descriptors') for _ in range(5)],
        decision('ask_user', question='Which further objective should be considered?'),
    ])
    for _ in range(8):
        state = service.advance(state['id'], 'alice', model)

    assert state['status'] == 'awaiting_user'
    assert len(state['results']['turn-2']['observations']) == 10
    # These are the unchanged counters shown in the UI: usage / total limit.
    assert state['metrics']['tool_actions'] == 1
    assert state['metrics']['operation_units'] == units
    assert state['metrics']['max_tool_actions'] == 20
    assert state['metrics']['max_operation_units'] == 50
    assert model.contexts[-1]['budget'] == {
        'used_agent_steps': 8, 'max_agent_steps': 100, 'remaining_agent_steps': 92,
        'used_tool_actions': 1, 'max_tool_actions': 20, 'remaining_tool_actions': 19,
        'used_operation_units': units, 'max_operation_units': 50,
        'remaining_operation_units': 50 - units,
    }
    assert model.contexts[0]['budget']['remaining_tool_actions'] == 20
    assert model.contexts[0]['budget']['remaining_operation_units'] == 50
    assert model.contexts[0]['budget']['remaining_agent_steps'] == 99


@pytest.mark.parametrize('max_actions,max_units', [(1, 2), (3, 3)])
def test_balances_follow_real_exhaustion_and_an_approved_increase(tmp_path, max_actions, max_units):
    service = make_service(tmp_path, units=2)
    state = service.create('alice', 'Evaluate batches')
    with service.ledger.connect() as db:
        db.execute('UPDATE campaigns SET max_actions=?,max_units=? WHERE id=?',
                   (max_actions, max_units, state['id']))
    model = ScriptedModel([
        decision('load_skill', skill_id='rdkit-descriptors'),
        calculate_batch(), calculate_batch(), calculate_batch(),
    ])
    for _ in range(3):
        state = service.advance(state['id'], 'alice', model)
    assert state['status'] == 'budget_exhausted'
    assert model.contexts[-1]['budget']['remaining_tool_actions'] == max_actions - 1
    assert model.contexts[-1]['budget']['remaining_operation_units'] == max_units - 2
    assert state['metrics']['tool_actions'] == 1
    assert state['metrics']['operation_units'] == 2
    assert set(state['results']) == {'turn-2'}

    service.extend_budget(state['id'], 'alice', 120, 5, 10)
    state = service.advance(state['id'], 'alice', model)
    assert model.contexts[-1]['budget'] == {
        'used_agent_steps': 4, 'max_agent_steps': 120, 'remaining_agent_steps': 116,
        'used_tool_actions': 1, 'max_tool_actions': 5, 'remaining_tool_actions': 4,
        'used_operation_units': 2, 'max_operation_units': 10, 'remaining_operation_units': 8,
    }
    assert state['status'] == 'ready'
    assert state['metrics']['tool_actions'] == 2
    assert state['metrics']['operation_units'] == 4
    assert set(state['results']) == {'turn-2', 'turn-4'}
