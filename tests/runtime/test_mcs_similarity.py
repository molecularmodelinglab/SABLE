"""OpenFE common-core admission, fingerprint independence and owned-library filtering."""
from copy import deepcopy
import importlib.util
import json
import math
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from jsonschema import Draft202012Validator, ValidationError
import pytest

from sable_runtime import common_core
from sable_runtime.common_core import score_candidates
from sable_runtime.contracts import Action, Budget
from sable_runtime.executor import Executor
from sable_runtime.ledger import Ledger
from sable_runtime.registry import SkillRegistry
from sable_runtime.similarity import score_candidates as tanimoto
from sable_runtime.skill_validation import validate_package


ROOT = Path(__file__).resolve().parents[2] / 'skills'
PACKAGE = ROOT / 'mcs-similarity'
OPERATION = json.loads((PACKAGE / 'manifest.json').read_text())['operations'][0]
REFERENCE = 'CC1=NC(=NN1)C=2C=CC(=CC2Cl)NC(=O)C=3C=CC=C(C3)N4C=NN=N4'
REPORTED = [
    ('mol-c5a3305e50d50741395e', 'Cc1nc(-c2ccc(NCCC(=O)Nc3cccc(-n4cnnn4)c3)cc2Cl)n[nH]1', 15, 30),
    ('mol-358648ef18d51f73956a', 'Cc1nc(-c2ccc(NC(=O)N(c3cccc(-n4cnnn4)c3)C(F)C(=O)Cl)cc2Cl)n[nH]1', 16, 33),
    ('mol-9f2d03feb44680e63475', 'Cc1nc(-c2ccc(NC(F)(F)C(=O)Nc3cccc(-n4cnnn4)c3)cc2Cl)n[nH]1', 15, 31),
]


def load(skill='mcs-similarity', file='operations'):
    spec = importlib.util.spec_from_file_location(skill.replace('-', '_') + '_' + file,
                                                 ROOT / skill / (file + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def candidate(identity, smiles):
    return {'id': identity, 'smiles': smiles}


def run_filter(inputs, results=None):
    Draft202012Validator(OPERATION['input_schema']).validate(inputs)
    context = SimpleNamespace(results=results or {},
        run_worker=lambda name, payload: load(file='worker').run(payload))
    result = load().filter_candidates(inputs, context)
    Draft202012Validator(OPERATION['output_schema']).validate(result)
    return result


def test_exact_boundary_uses_smaller_heavy_atom_count_without_rounding():
    rows = [candidate('boundary', 'CCCN(C)C')]
    result = run_filter({'reference_smiles': 'CCCOC', 'candidates': rows})
    score = result['similarity']['scores'][0]
    assert score['core_atoms'] == 3
    assert (score['reference_heavy_atoms'], score['candidate_heavy_atoms']) == (5, 6)
    assert score['core_fraction'] == score['reference_coverage'] == .6
    assert score['candidate_coverage'] == .5
    assert score['perturbed_atoms'] == 5
    assert result['candidates'] == rows
    assert score_candidates('CCCOC', rows, math.nextafter(.6, 1))['candidates'] == []
    reversed_score = score_candidates('CCCN(C)C', [candidate('reverse', 'CCCOC')])['similarity']['scores'][0]
    assert reversed_score['core_fraction'] == .6
    assert reversed_score['reference_coverage'] == .5


@pytest.mark.parametrize('identity,smiles,core,heavy', REPORTED)
def test_reported_high_tanimoto_failures_are_excluded_before_submission(identity, smiles, core, heavy):
    rows = [candidate(identity, smiles)]
    assert tanimoto(REFERENCE, rows)['similarity']['scores'][0]['similarity'] > .7
    result = score_candidates(REFERENCE, rows)
    score = result['similarity']['scores'][0]
    assert (score['core_atoms'], score['reference_heavy_atoms'], score['candidate_heavy_atoms']) == (core, 27, heavy)
    assert score['core_fraction'] == core / 27
    assert result['exclusions'][0]['reason'] == 'below_core_fraction'
    assert result['candidates'] == []
    context = SimpleNamespace(read_artifact=Mock(), submit_job=Mock())
    with pytest.raises(ValueError, match='MCS core coverage >= 0.60'):
        load('openfe').create({'protocol': 'rbfe', 'reference': 'ref',
            'ligands': [candidate('ref', REFERENCE), *rows]}, context)
    context.read_artifact.assert_not_called()
    context.submit_job.assert_not_called()


def test_no_hidden_tanimoto_gate_on_filter_or_openfe():
    rows = [candidate('toluene', 'Cc1ccccc1')]
    assert tanimoto('c1ccccc1', rows)['candidates'] == []
    assert score_candidates('c1ccccc1', rows)['candidates'] == rows
    evidence = load('openfe')._validate_ligands({'protocol': 'rbfe', 'reference': 'ref',
        'ligands': [candidate('ref', 'c1ccccc1'), *rows]})
    assert evidence['scores'][0]['core_fraction'] == 1


def test_ring_to_chain_and_ring_size_changes_do_not_pass_using_partial_rings():
    result = score_candidates('C1CCCCC1', [candidate('chain', 'CCCCCC'), candidate('small', 'C1CCCC1')])
    assert result['candidates'] == []
    assert all(score['core_atoms'] == 0 for score in result['similarity']['scores'])


def test_fused_ring_break_is_excluded_even_with_high_coverage():
    result = score_candidates('c1ccccc1', [candidate('fused', 'c1ccc2ccccc2c1')])
    score = result['similarity']['scores'][0]
    assert score['core_fraction'] == 1 and score['breaks_ring']
    assert result['exclusions'][0]['reason'] == 'ring_break'


def test_hydrogens_do_not_inflate_core_and_input_stereochemistry_is_preserved():
    rows = [candidate('opposite', '[H]O[C@@H](C)F')]
    result = run_filter({'reference_smiles': 'C[C@@H](O)F', 'candidates': rows})
    assert result['candidates'] == rows
    assert result['similarity']['scores'][0]['core_atoms'] == 4
    assert result['similarity']['scores'][0]['canonical_smiles'] == 'C[C@H](O)F'
    assert result['similarity']['settings']['match_chiral_tag'] is False


@pytest.mark.parametrize('reference', ['', 'invalid', 'CCO.O', '[H][H]'])
def test_invalid_reference_fails(reference):
    with pytest.raises(ValueError, match='Reference'):
        score_candidates(reference, [])


def test_invalid_candidates_and_timeouts_are_unassessed_without_fabricated_scores(monkeypatch):
    monkeypatch.setattr(common_core.rdFMCS, 'FindMCS', lambda *a, **kw: SimpleNamespace(canceled=True))
    result = run_filter({'reference_smiles': 'CCO', 'candidates': [
        candidate('invalid', 'invalid'), candidate('salt', 'CCO.O'),
        candidate('hydrogen', '[H][H]'), candidate('timeout', 'CCN')]})
    assert result['candidates'] == result['similarity']['scores'] == []
    assert result['summary']['invalid_count'] == 3
    assert result['summary']['timeout_count'] == 1
    assert result['exclusions'][-1] == {
        'candidate_id': 'timeout', 'input_smiles': 'CCN', 'reason': 'mcs_timeout'}


def test_total_deadline_fails_instead_of_returning_partial_library(monkeypatch):
    clock = iter([0, 0, 0, 81, 81])
    monkeypatch.setattr(common_core.time, 'monotonic', lambda: next(clock))
    core = Mock(wraps=common_core._core)
    monkeypatch.setattr(common_core, '_core', core)
    with pytest.raises(ValueError, match='calculation budget'):
        score_candidates('c1ccccc1', [candidate('first', 'Cc1ccccc1'), candidate('second', 'Oc1ccccc1')])
    assert core.call_count == 1


@pytest.mark.parametrize('threshold', [.59, 1.1, True, float('nan'), float('inf')])
def test_required_threshold_cannot_be_relaxed(threshold):
    with pytest.raises(ValueError, match='between 0.60 and 1'):
        score_candidates('CCO', [], threshold)


def test_duplicate_ids_are_rejected():
    with pytest.raises(ValueError, match='unique'):
        score_candidates('CCO', [candidate('same', 'CCO'), candidate('same', 'CCN')])


@pytest.mark.parametrize('inputs', [
    {'reference_smiles': 'CCO'},
    {'reference_smiles': 'CCO', 'source_action_id': 'source', 'candidates': [candidate('a', 'CCO')]},
    {'reference_smiles': 'CCO', 'candidates': [candidate('a', 'CCO')], 'min_core_fraction': .59},
])
def test_schema_rejects_ambiguous_inputs_and_relaxed_cutoff(inputs):
    with pytest.raises(ValidationError):
        Draft202012Validator(OPERATION['input_schema']).validate(inputs)


@pytest.mark.parametrize('source', [None, {'kind': 'remote_job'}, {'kind': 'recommendation'}])
def test_source_must_be_a_completed_library(source):
    with pytest.raises(ValueError, match='candidate-library'):
        run_filter({'source_action_id': 'source', 'reference_smiles': 'CCO'}, {'source': source})


@pytest.mark.parametrize('rows', [[], [candidate('low', 'CCCCCC')]])
def test_empty_result_does_not_restore_candidates(rows):
    source = {'kind': 'candidate_library', 'candidates': rows}
    result = run_filter({'source_action_id': 'source', 'reference_smiles': 'c1ccccc1'}, {'source': source})
    assert result['candidates'] == [] and result['summary']['retained_count'] == 0


def test_full_owned_library_preserves_ids_constraints_and_feeds_selection(tmp_path):
    assert validate_package(PACKAGE).manifest.version == '1.0.0'
    registry = SkillRegistry()
    registry.install(PACKAGE)
    skill = registry.get('mcs-similarity', '1.0.0')
    ledger = Ledger(tmp_path / 'core.sqlite')
    ledger.create_campaign('campaign', 'alice', Budget(max_actions=3, max_units=3))
    source = {'kind': 'candidate_library', 'starting_smiles': 'c1ccccc1',
        'candidates': [candidate('drop', 'CCCCCC'), *[candidate(f'keep{i}', 'Cc1ccccc1') for i in range(1001)]],
        'constraints': {'scaffold_smarts': 'c1ccccc1', 'property_filters': [
            {'property': 'molecular_weight', 'minimum': 70, 'maximum': 120}]}}
    snapshot = deepcopy(source)
    action = SimpleNamespace(campaign_id='campaign', action_id='enumeration')
    ledger.claim(action, 'alice', 'fixture', 0, {})
    ledger.finish(action, 'alice', 'succeeded', source)
    executor = Executor(registry, ledger, grants={'alice': {('mcs-similarity', '1.0.0', 'filter')}})
    filtered = executor.execute(Action(campaign_id='campaign', action_id='filtered', skill_id='mcs-similarity',
        skill_version='1.0.0', skill_digest=skill.digest, operation_id='filter',
        inputs={'source_action_id': 'enumeration', 'reference_smiles': 'c1ccccc1'}), owner='alice')
    assert filtered['summary']['input_count'] == 1002
    assert filtered['candidates'] == source['candidates'][1:]
    assert filtered['constraints'] == source['constraints']
    assert filtered['starting_smiles'] == source['starting_smiles']
    assert filtered['provenance']['source_action_id'] == 'enumeration'
    assert source == snapshot
    received = []
    def optimizer(name, payload):
        received.append(payload)
        return {'recommended_ids': ['keep1000']}
    batch = load('baybe').recommend({'library_action_id': 'filtered', 'measurement_action_ids': [],
        'targets': [{'name': 'openfe_relative_binding_free_energy', 'mode': 'MIN'}],
        'strategy': 'single', 'max_rounds': 1, 'batch_size': 1},
        SimpleNamespace(results={'enumeration': source, 'filtered': filtered}, run_worker=optimizer))
    assert 'drop' not in received[0]['search_space']
    assert batch['candidates'] == [candidate('keep1000', 'Cc1ccccc1')]
