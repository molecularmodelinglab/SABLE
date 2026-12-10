"""Optional fingerprint filtering, inclusive cutoff, provenance and executable skill contracts."""
from copy import deepcopy
import importlib.util
import json
import math
from pathlib import Path
from types import SimpleNamespace

from jsonschema import Draft202012Validator, ValidationError
import pytest

from sable_runtime.contracts import Action, Budget
from sable_runtime.executor import Executor
from sable_runtime.ledger import Ledger
from sable_runtime.registry import SkillRegistry
from sable_runtime.science import resolve_library
from sable_runtime.similarity import score_candidates
from sable_runtime.skill_validation import validate_package


ROOT = Path(__file__).resolve().parents[2] / 'skills'
PACKAGE = ROOT / 'tanimoto-similarity'
MANIFEST = json.loads((PACKAGE / 'manifest.json').read_text())
OPERATION = MANIFEST['operations'][0]
REFERENCE = 'CCCC(C)C'
BOUNDARY = 'CCCCC(C)C'  # Morgan bit intersection/union = 9/15 = 0.6.


def load(name, file='operations'):
    spec = importlib.util.spec_from_file_location(name.replace('-', '_') + '_' + file,
                                                 ROOT / name / (file + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def candidate(identity, smiles):
    return {'id': identity, 'smiles': smiles}


def run_filter(inputs, results=None):
    Draft202012Validator(OPERATION['input_schema']).validate(inputs)
    context = SimpleNamespace(results=results or {},
                              run_worker=lambda name, payload: load('tanimoto-similarity', 'worker').run(payload))
    result = load('tanimoto-similarity').filter_candidates(inputs, context)
    Draft202012Validator(OPERATION['output_schema']).validate(result)
    return result


def library(candidates):
    return {'kind': 'candidate_library', 'starting_smiles': 'CCO', 'candidates': candidates,
            'constraints': {'scaffold_smarts': None, 'property_filters': []},
            'exclusions': [{'source_index': 0, 'reason': 'seed_or_duplicate'}],
            'provenance': {'tool': 'HEALER'}}


def test_known_tanimoto_values_and_inclusive_boundary_without_rounding():
    rows = [candidate('self', REFERENCE), candidate('boundary', BOUNDARY), candidate('unrelated', 'c1ccccc1')]
    result = score_candidates(REFERENCE, rows)
    assert [row['similarity'] for row in result['similarity']['scores']] == [1.0, .6, 0.0]
    assert [row['id'] for row in result['candidates']] == ['self', 'boundary']
    stricter = score_candidates(REFERENCE, rows, math.nextafter(.6, 1))
    assert [row['id'] for row in stricter['candidates']] == ['self']
    assert stricter['exclusions'][0]['similarity'] == .6


def test_canonical_equivalence_and_fingerprint_provenance():
    result = run_filter({'reference_smiles': 'CCO', 'candidates': [candidate('ethanol', 'OCC')]})
    assert result['candidates'] == [candidate('ethanol', 'OCC')]
    calculation = result['similarity']
    assert calculation['scores'][0]['canonical_smiles'] == 'CCO'
    assert calculation['scores'][0]['similarity'] == 1
    assert calculation['fingerprint'] == {
        'type': 'Morgan', 'radius': 2, 'n_bits': 2048, 'include_chirality': True, 'use_bond_types': True}
    assert calculation['rdkit_version']
    assert result['provenance']['source_action_id'] is None
    assert result['constraints'] == {'scaffold_smarts': None, 'property_filters': []}


def test_stereochemistry_is_not_erased():
    result = score_candidates('C[C@H](O)F', [candidate('same', 'C[C@H](O)F'), candidate('opposite', 'C[C@@H](O)F')])
    same, opposite = result['similarity']['scores']
    assert same['similarity'] == 1
    assert opposite['similarity'] < 1
    assert same['canonical_smiles'] != opposite['canonical_smiles']


@pytest.mark.parametrize('reference', ['not-smiles', '', 'CCO.O'])
def test_invalid_reference_fails_instead_of_filtering_against_a_guess(reference):
    with pytest.raises(ValueError, match='Reference'):
        score_candidates(reference, [candidate('a', 'CCO')])


def test_invalid_candidates_are_excluded_without_fabricated_zero_scores():
    result = run_filter({'reference_smiles': REFERENCE, 'candidates': [
        candidate('keep', BOUNDARY), candidate('low', 'c1ccccc1'),
        candidate('broken', 'not-smiles'), candidate('mixture', 'CCO.O')]})
    assert result['candidates'] == [candidate('keep', BOUNDARY)]
    assert result['summary'] == {'input_count': 4, 'retained_count': 1, 'excluded_count': 3,
                                 'below_threshold_count': 1, 'invalid_count': 2}
    assert [row['candidate_id'] for row in result['similarity']['scores']] == ['keep', 'low']
    assert all('similarity' not in row for row in result['exclusions'][1:])


def test_full_recorded_library_identity_and_constraints_survive_filtering():
    original = library([candidate(f'low-{i}', 'c1ccccc1') for i in range(25)] + [candidate('keep', BOUNDARY)])
    before = deepcopy(original)
    result = run_filter({'reference_smiles': REFERENCE, 'source_action_id': 'enumeration'}, {'enumeration': original})
    assert result['summary']['input_count'] == 26
    assert result['candidates'] == [candidate('keep', BOUNDARY)]
    assert result['starting_smiles'] == 'CCO'  # Enumeration seed is not silently used as the reference.
    assert result['similarity']['reference_smiles'] == REFERENCE
    assert result['provenance']['source_action_id'] == 'enumeration'
    assert result['constraints']['property_filters'] == original['constraints']['property_filters']
    assert result['constraints'] == original['constraints']
    assert original == before
    assert resolve_library({'filtered': result}, 'filtered') is result


@pytest.mark.parametrize('candidates', [[], [candidate('low', 'c1ccccc1')]])
def test_empty_result_does_not_restore_excluded_candidates(candidates):
    result = run_filter({'reference_smiles': REFERENCE, 'source_action_id': 'enumeration'},
                        {'enumeration': library(candidates)})
    assert result['candidates'] == []
    assert result['summary']['retained_count'] == 0


def test_chained_filters_keep_original_constraints_and_record_each_reference():
    first = run_filter({'reference_smiles': REFERENCE, 'source_action_id': 'enumeration'},
                       {'enumeration': library([candidate('keep', BOUNDARY)])})
    second = run_filter({'reference_smiles': BOUNDARY, 'source_action_id': 'first', 'minimum_similarity': 1},
                        {'first': first})
    assert first['constraints'] == second['constraints']
    assert first['similarity']['reference_smiles'] == REFERENCE
    assert first['similarity']['minimum_similarity'] == .6
    assert second['similarity']['reference_smiles'] == BOUNDARY
    assert second['similarity']['minimum_similarity'] == 1
    assert second['provenance']['source_action_id'] == 'first'


@pytest.mark.parametrize('result', [None, {'kind': 'remote_job'}, {'kind': 'recommendation', 'candidates': []}])
def test_only_successful_recorded_libraries_can_be_sources(result):
    with pytest.raises(ValueError, match='candidate-library'):
        run_filter({'reference_smiles': REFERENCE, 'source_action_id': 'source'}, {'source': result})


def test_duplicate_ids_are_rejected():
    with pytest.raises(ValueError, match='unique'):
        run_filter({'reference_smiles': REFERENCE, 'candidates': [candidate('a', REFERENCE), candidate('a', BOUNDARY)]})


@pytest.mark.parametrize('threshold', [-.1, 1.1, True, float('nan'), float('inf')])
def test_invalid_threshold_rejected(threshold):
    with pytest.raises(ValueError, match='finite number'):
        score_candidates(REFERENCE, [], threshold)


@pytest.mark.parametrize('inputs', [
    {'reference_smiles': REFERENCE},
    {'source_action_id': 'library'},
    {'reference_smiles': REFERENCE, 'source_action_id': 'library', 'candidates': [candidate('a', REFERENCE)]},
    {'reference_smiles': REFERENCE, 'candidates': []},
    {'reference_smiles': REFERENCE, 'candidates': [candidate('a', REFERENCE)], 'minimum_similarity': 60},
])
def test_schema_rejects_ambiguous_inputs_and_percent_instead_of_fraction(inputs):
    with pytest.raises(ValidationError):
        Draft202012Validator(OPERATION['input_schema']).validate(inputs)


def test_skill_executes_in_worker_and_filtered_library_feeds_scoring_and_selection(tmp_path):
    assert validate_package(PACKAGE).manifest.version == '1.1.0'
    registry = SkillRegistry()
    for name in ('tanimoto-similarity', 'rdkit-descriptors', 'baybe'):
        registry.install(ROOT / name)
    assert ('tanimoto-similarity', '1.1.0') in registry.available()
    ledger = Ledger(tmp_path / 'similarity.sqlite')
    ledger.create_campaign('campaign', 'alice', Budget(max_actions=5, max_units=5))
    seed = SimpleNamespace(campaign_id='campaign', action_id='enumeration')
    original = library([candidate('low', 'c1ccccc1'), candidate('keep', BOUNDARY)])
    ledger.claim(seed, 'alice', 'fixture', 1, {})
    ledger.finish(seed, 'alice', 'succeeded', original)
    grants = {('tanimoto-similarity', '1.1.0', 'filter'), ('rdkit-descriptors', '1.3.0', 'calculate'),
              ('baybe', '1.4.0', 'rank')}
    executor = Executor(registry, ledger, grants={'alice': grants})

    def execute(name, version, operation, action_id, inputs):
        skill = registry.get(name, version)
        return executor.execute(Action(campaign_id='campaign', action_id=action_id, skill_id=name,
            skill_version=version, skill_digest=skill.digest, operation_id=operation, inputs=inputs), owner='alice')

    filtered = execute('tanimoto-similarity', '1.1.0', 'filter', 'filtered',
                       {'reference_smiles': REFERENCE, 'source_action_id': 'enumeration'})
    descriptors = execute('rdkit-descriptors', '1.3.0', 'calculate', 'scored',
                          {'source_action_id': 'filtered', 'properties': ['qed']})
    assert [row['candidate_id'] for row in descriptors['observations']] == ['keep']
    assert descriptors['library_action_id'] == 'filtered'

    # Exercise BayBE's real library resolution and batch construction without an expensive optimizer fit.
    received = []
    def optimizer(name, payload):
        received.append(payload)
        return {'recommended_ids': ['keep']}
    batch = load('baybe').recommend({'library_action_id': 'filtered', 'measurement_action_ids': [],
        'targets': [{'name': 'qed', 'mode': 'MAX'}], 'strategy': 'single', 'max_rounds': 1, 'batch_size': 1},
        SimpleNamespace(results={'enumeration': original, 'filtered': filtered}, run_worker=optimizer))
    assert received[0]['search_space'] == {'keep': BOUNDARY}
    assert batch['candidates'] == filtered['candidates']
    report = execute('baybe', '1.4.0', 'rank', 'ranked', {
        'library_action_id': 'filtered', 'measurement_action_ids': ['scored'],
        'targets': [{'name': 'qed', 'mode': 'MAX'}], 'strategy': 'single'})
    assert report['library_action_id'] == 'filtered'
    assert report['library_size'] == report['evaluated_candidates'] == 1
    assert report['constraints'] == original['constraints']
    assert [row['molecule_id'] for row in report['rankings']] == ['keep']
