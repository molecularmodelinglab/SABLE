"""Owned Boltz complexes feed OpenFE without model-written coordinates or provider calls."""
from copy import deepcopy
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import gemmi
from jsonschema import Draft202012Validator, ValidationError
import pytest
from rdkit import Chem
from rdkit.Chem import AllChem

from sable_runtime.artifacts import ArtifactStore
from sable_runtime.contracts import Action, Budget
from sable_runtime.executor import Executor, ServiceBinding
from sable_runtime.jobs import JobManager
from sable_runtime.ledger import Ledger
from sable_runtime.registry import SkillRegistry


PACKAGE = Path(__file__).resolve().parents[2] / 'skills' / 'openfe'
MANIFEST = json.loads((PACKAGE / 'manifest.json').read_text())
INPUT = next(op['input_schema'] for op in MANIFEST['operations'] if op['id'] == 'create_from_boltz')
REFERENCE, CANDIDATE = 'CCCC(C)C', 'CCCCC(C)C'


def load(file):
    spec = importlib.util.spec_from_file_location('openfe_boltz_' + file, PACKAGE / (file + '.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def complex_structure(smiles=REFERENCE):
    """Small artificial protein/ligand fixture, not a physically validated complex."""
    structure = gemmi.Structure()
    structure.name = 'test_boltz'
    model = gemmi.Model('1')
    protein = gemmi.Chain('A')
    for index, name in enumerate(['ALA', 'GLY', 'SER'], 1):
        residue = gemmi.Residue()
        residue.name, residue.seqid, residue.het_flag = name, gemmi.SeqId(index, ' '), 'A'
        for offset, (label, element) in enumerate([('N', 'N'), ('CA', 'C'), ('C', 'C'), ('O', 'O')]):
            atom = gemmi.Atom()
            atom.name, atom.element = label, gemmi.Element(element)
            atom.pos = gemmi.Position(index * 4 + offset, offset % 2, 0.2 * offset)
            residue.add_atom(atom)
        protein.add_residue(residue)
    model.add_chain(protein)
    ligand = gemmi.Chain('L')
    residue = gemmi.Residue()
    residue.name, residue.seqid, residue.het_flag = 'LIG', gemmi.SeqId(1, ' '), 'H'
    molecule = Chem.AddHs(Chem.MolFromSmiles(smiles))
    assert AllChem.EmbedMolecule(molecule, randomSeed=42) == 0
    for index, rd_atom in enumerate(molecule.GetAtoms()):
        atom = gemmi.Atom()
        atom.name, atom.element = f'{rd_atom.GetSymbol()}{index + 1}', gemmi.Element(rd_atom.GetSymbol())
        position = molecule.GetConformer().GetAtomPosition(index)
        atom.pos = gemmi.Position(position.x, position.y + 5, position.z)
        residue.add_atom(atom)
    ligand.add_residue(residue)
    model.add_chain(ligand)
    structure.add_model(model)
    structure.setup_entities()
    return structure


def serialize(structure, file_format='cif'):
    return structure.make_mmcif_document().as_string() if file_format == 'cif' else structure.make_pdb_string()


def measurement(identity, smiles):
    return {'id': identity, 'smiles': smiles, 'metrics': {'affinity': -2},
            'structure': {'id': 'artifact-' + identity}}


def prediction(row):
    return {'kind': 'boltz_prediction', 'provider': 'self_hosted',
            'protein_scope_id': 'boltz-target:fixture', 'measurement': row}


def sources(provider='self_hosted'):
    reference, candidate = measurement('seed', REFERENCE), measurement('candidate', CANDIDATE)
    if provider == 'platform':
        return {'screen': {'kind': 'boltz_screen', 'provider': 'platform',
                           'protein_scope_id': 'boltz-target:fixture', 'library_action_id': 'library',
                           'measurements': [reference, candidate], 'exclusions': []}}
    return {'reference': prediction(reference),
            'screen': {'kind': 'remote_batch_result', 'results': [prediction(candidate)], 'failures': []}}


def prepare(provider='self_hosted', file_format='cif', protocol='rbfe'):
    results = sources(provider)
    artifacts = {'artifact-seed': serialize(complex_structure(), file_format),
                 'artifact-candidate': serialize(complex_structure(CANDIDATE), file_format)}
    inputs = {'protocol': protocol, 'source_action_ids': list(results)}
    if protocol != 'abfe':
        inputs['reference'] = 'seed'
    context = SimpleNamespace(results=results, campaign_id='owned', action_id='create-from-boltz',
        read_artifact=Mock(side_effect=artifacts.__getitem__),
        submit_job=Mock(return_value={'kind': 'remote_job', 'job_id': 'fixture', 'status': 'queued'}))
    return inputs, context, artifacts


@pytest.mark.parametrize('provider', ['self_hosted', 'platform'])
@pytest.mark.parametrize('file_format', ['cif', 'pdb'])
@pytest.mark.parametrize('protocol', ['rbfe', 'septop', 'abfe'])
def test_completed_boltz_structures_become_valid_combined_structure_requests(provider, file_format, protocol, monkeypatch):
    monkeypatch.setenv('OPENFE_EXECUTION_PROFILE', 'local_multi')
    inputs, context, artifacts = prepare(provider, file_format, protocol)
    Draft202012Validator(INPUT).validate(inputs)
    assert load('operations').create_from_boltz(inputs, context)['kind'] == 'remote_job'
    payload = context.submit_job.call_args.args[1]
    assert payload['repeats'] == 3
    assert payload['execution_profile'] == 'local_multi'
    assert payload['coordinate_source'] == 'boltz'
    assert [row['id'] for row in payload['ligands']] == ['seed', 'candidate']
    assert {row['artifact_id'] for row in payload['structure_sources']} == set(artifacts)
    assert payload['protein_scope_id'] == 'boltz-target:fixture'
    assert payload['ligands'][0]['protein_chains'] == ['A']
    assert payload['ligands'][0]['selector'] == {'chain': 'L', 'resname': 'LIG', 'resid': 1}
    remote = load('remote')
    request = Mock(return_value={'name': payload['campaign_name'], 'protocol': protocol})
    monkeypatch.setattr(remote, '_request', request)
    result = remote.submit_create(payload, SimpleNamespace())
    Draft202012Validator(MANIFEST['remote_jobs']['create']['output_schema']).validate(result['result'])
    assert request.call_args.args[1:] == ('POST', '/campaigns/upload')
    campaign = json.loads(request.call_args.kwargs['data']['campaign'])
    assert campaign['execution'] == {'profile': 'local_multi', 'repeats': 3}
    assert result['result']['execution_profile'] == 'local_multi'
    files = request.call_args.kwargs['files']
    assert [file[1][0] for file in files] == [f'complex_0.{file_format}', f'complex_1.{file_format}']
    assert [file[1][1].decode() for file in files] == list(artifacts.values())
    if protocol == 'abfe':
        assert 'alignment' not in campaign
        assert campaign['neutralize_ligands'] is False
        assert campaign['complexes'][0]['protein'] == {'chains': ['A']}
        assert campaign['complexes'][0]['ligand']['selector']['chain'] == 'L'
    else:
        assert campaign['reference'] == 'seed'
        assert campaign['alignment'] == {'pose': 'mcs'}
        assert campaign['protein'] == {'chains': ['A']}
        assert campaign['network'] == {'method': 'radial', 'central_ligand': 'seed'}
        assert all('structure' in ligand and 'path' not in ligand and 'pose' not in ligand for ligand in campaign['ligands'])


def test_selection_uses_only_requested_recorded_molecules_and_keeps_explicit_repeats():
    inputs, context, artifacts = prepare('platform')
    context.results['screen']['measurements'].append(measurement('not-selected', 'CCO'))
    inputs.update(candidate_ids=['seed', 'candidate'], repeats=5)
    load('operations').create_from_boltz(inputs, context)
    payload = context.submit_job.call_args.args[1]
    assert payload['repeats'] == 5
    assert {row['id'] for row in payload['ligands']} == {'seed', 'candidate'}
    assert context.read_artifact.call_count == 2


def test_missing_structure_stops_before_submission_without_repeating_boltz():
    inputs, context, _ = prepare()
    row = context.results['reference']['measurement']
    row.pop('structure')
    row['structure_status'] = 'No structure returned'
    with pytest.raises(ValueError, match='no retained structure for seed'):
        load('operations').create_from_boltz(inputs, context)
    context.submit_job.assert_not_called()


@pytest.mark.parametrize('result', [None, {'kind': 'remote_job'}, {'kind': 'candidate_library', 'candidates': []}])
def test_pending_or_unrelated_actions_are_not_structure_evidence(result):
    inputs, context, _ = prepare()
    context.results['reference'] = result
    with pytest.raises(ValueError, match='completed Boltz'):
        load('operations').create_from_boltz(inputs, context)
    context.read_artifact.assert_not_called()
    context.submit_job.assert_not_called()


def test_mixed_targets_are_rejected_before_reading_artifacts():
    inputs, context, _ = prepare()
    context.results['reference']['protein_scope_id'] = 'boltz-target:different'
    with pytest.raises(ValueError, match='same protein sequences'):
        load('operations').create_from_boltz(inputs, context)
    context.read_artifact.assert_not_called()
    context.submit_job.assert_not_called()


def test_rbfe_still_rejects_low_similarity_before_coordinate_work():
    inputs, context, _ = prepare()
    context.results['screen']['results'][0]['measurement']['smiles'] = 'c1ccccc1'
    with pytest.raises(ValueError, match='MCS core coverage >= 0.60'):
        load('operations').create_from_boltz(inputs, context)
    context.read_artifact.assert_not_called()
    context.submit_job.assert_not_called()


def test_ambiguous_repeated_molecule_identity_is_rejected():
    inputs, context, _ = prepare()
    context.results['screen']['results'].append(deepcopy(context.results['reference']))
    with pytest.raises(ValueError, match='Ambiguous repeated molecule ID'):
        load('operations').create_from_boltz(inputs, context)
    context.submit_job.assert_not_called()


def test_target_residue_mismatch_is_detected_even_with_same_scope_metadata():
    inputs, context, artifacts = prepare()
    altered = complex_structure(CANDIDATE)
    altered[0]['A'][1].name = 'ALA'
    artifacts['artifact-candidate'] = serialize(altered)
    with pytest.raises(ValueError, match='different protein chains or residue sequences'):
        load('operations').create_from_boltz(inputs, context)
    context.submit_job.assert_not_called()


@pytest.mark.parametrize('case', ['no_ligand', 'extra_ligand', 'multiple_models', 'alternate_location', 'duplicate_atom', 'nonfinite'])
def test_ambiguous_or_unusable_complexes_fail_preflight(case):
    structure = complex_structure()
    if case == 'no_ligand':
        del structure[0]['L']
    elif case == 'extra_ligand':
        extra = structure[0]['L'].clone()
        extra.name = 'M'
        structure[0].add_chain(extra)
    elif case == 'multiple_models':
        extra = structure[0].clone()
        extra.num = 2
        structure.add_model(extra)
    elif case == 'alternate_location':
        structure[0]['L'][0][0].altloc = 'A'
    elif case == 'duplicate_atom':
        structure[0]['L'][0][1].name = structure[0]['L'][0][0].name
    else:
        structure[0]['L'][0][0].pos.x = float('nan')
    with pytest.raises(ValueError):
        load('operations')._inspect_complex(serialize(structure), REFERENCE)


def test_ligand_atom_inventory_must_match_recorded_chemistry():
    with pytest.raises(ValueError, match='atoms do not match'):
        load('operations')._inspect_complex(serialize(complex_structure('CCO')), 'CCC')


@pytest.mark.parametrize('updates', [{'reference': None}, {'candidate_ids': []}, {'repeats': 0}, {'repeats': 21}, {'repeats': True}])
def test_new_operation_schema_rejects_invalid_network_inputs(updates):
    inputs = {'protocol': 'rbfe', 'source_action_ids': ['screen'], 'reference': 'seed', **updates}
    with pytest.raises(ValidationError):
        Draft202012Validator(INPUT).validate(inputs)


def test_owned_action_and_artifact_references_queue_once_and_replay(tmp_path):
    registry = SkillRegistry()
    registry.install(PACKAGE)
    ledger = Ledger(tmp_path / 'openfe.sqlite')
    ledger.create_campaign('campaign', 'alice', Budget(max_actions=5, max_units=5))
    ledger.create_campaign('other', 'bob', Budget(max_actions=5, max_units=5))
    artifacts = ArtifactStore(ledger)
    results = sources('platform')
    for row in results['screen']['measurements']:
        row['structure'] = artifacts.put('campaign', 'alice', row['id'] + '.cif', serialize(complex_structure(row['smiles'])))
    seed = SimpleNamespace(campaign_id='campaign', action_id='screen')
    ledger.claim(seed, 'alice', 'fixture', 1, {})
    ledger.finish(seed, 'alice', 'succeeded', results['screen'])
    services = {'openfe': ServiceBinding('https://provider.invalid')}
    jobs = JobManager(ledger, registry, services=services)
    skill = registry.get('openfe', MANIFEST['version'])
    executor = Executor(registry, ledger, grants={'alice': {('openfe', MANIFEST['version'], 'create_from_boltz')}},
                        artifacts=artifacts, jobs=jobs, services=services)
    action = Action(campaign_id='campaign', action_id='created', skill_id='openfe', skill_version=MANIFEST['version'],
                    skill_digest=skill.digest, operation_id='create_from_boltz',
                    inputs={'protocol': 'rbfe', 'source_action_ids': ['screen'], 'reference': 'seed'})
    result = executor.execute(action, owner='alice')
    assert result['kind'] == 'remote_job'
    assert executor.execute(action, owner='alice') == result
    assert len(jobs.list('campaign', 'alice')) == 1
    assert jobs.list('campaign', 'alice')[0]['status'] == 'queued'
    with pytest.raises(PermissionError):
        artifacts.read('other', 'bob', results['screen']['measurements'][0]['structure']['id'])
