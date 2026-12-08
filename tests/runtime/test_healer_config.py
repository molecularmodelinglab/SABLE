"""Shared HEALER configuration, frozen execution settings and input validation."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
import yaml

from sable_runtime.enumeration import healer_settings
from sable_runtime.healer_config import CONFIG_PATH, load_healer_config


ROOT = Path(__file__).resolve().parents[2]


def module(skill, file):
    spec = importlib.util.spec_from_file_location(file, ROOT / 'skills' / skill / f'{file}.py')
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


@pytest.fixture
def config(tmp_path, monkeypatch):
    path = tmp_path / 'healer.yml'
    path.write_bytes(CONFIG_PATH.read_bytes())
    monkeypatch.setenv('SABLE_HEALER_CONFIG', str(path))
    return path


def change(path, section, key, value):
    data = yaml.safe_load(path.read_text())
    data[section][key] = value
    path.write_text(yaml.safe_dump(data))


def test_config_can_be_read_from_another_working_directory(config, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv('SABLE_HEALER_CONFIG')
    settings = healer_settings({}, local=True)
    assert settings['stock'] == 'combined_stock'
    assert settings['max_evals_per_comp'] == 5_000_000
    assert settings['max_total_products'] == 8000


def test_explicit_inputs_override_file_without_environment_overrides(config, monkeypatch):
    change(config, 'defaults', 'max_total_products', 12000)
    change(config, 'defaults', 'n_compositions', 130)
    assert healer_settings({})['max_total_products'] == 12000
    monkeypatch.setenv('HEALER_MAX_TOTAL_PRODUCTS', '11000')
    monkeypatch.setenv('HEALER_N_COMPOSITIONS', '2')
    monkeypatch.setenv('HEALER_STOCK', 'ignored-stock')
    monkeypatch.setenv('SABLE_MAX_ENUMERATION_PRODUCTS', '1')
    assert healer_settings({})['max_total_products'] == 12000
    assert healer_settings({})['stock'] == 'combined_stock'
    settings = healer_settings({'max_total_products': 25, 'reaction_tags': ['amide'], 'seed': 17}, local=True)
    assert settings['max_total_products'] == 25
    assert settings['n_compositions'] == 130
    assert settings['reaction_tags'] == ['amide'] and settings['seed'] == 17
    assert 'seed' not in settings['local']


@pytest.mark.parametrize('section,key,value', [
    ('defaults', 'max_evals_per_comp', 0),
    ('defaults', 'max_evals_per_comp', True),
    ('defaults', 'randomize_compositions', 'false'),
    ('defaults', 'sim_threshold', 1.1),
    ('local', 'min_similarity', float('nan')),
    ('defaults', 'site_rules', {'MW': [500, 0]}),
    ('defaults', 'max_evals_per_composition', 10),
    ('defaults', 'n_compositions', 1001),
    ('defaults', 'max_total_products', 20001),
    ('defaults', 'mode', 'UnknownHEALER'),
])
def test_invalid_config_stops_before_worker_or_submission(config, section, key, value):
    change(config, section, key, value)
    context = SimpleNamespace(run_worker=Mock(), submit_job=Mock())
    for skill, handler in [('healer', 'enumerate_analogs'), ('healer-api', 'enumerate')]:
        with pytest.raises(ValueError):
            getattr(module(skill, 'operations'), handler)({'starting_smiles': 'CCO'}, context)
    context.run_worker.assert_not_called()
    context.submit_job.assert_not_called()


def test_missing_or_malformed_file_never_silently_falls_back(config):
    config.write_text('defaults: [')
    with pytest.raises(ValueError, match='Cannot read HEALER configuration'):
        load_healer_config()
    config.unlink()
    with pytest.raises(ValueError, match='Cannot read HEALER configuration'):
        load_healer_config()


@pytest.mark.parametrize('inputs', [
    {'mode': 'SiteHEALER', 'reactive_sites': [0], 'seed': 42},
    {'mode': 'FragmentHEALER', 'retro_tree_depth': 3},
    {'mode': 'MoleculeHEALER', 'site_rules': {'MW': [0, 300]}},
])
def test_both_skills_reject_arguments_the_selected_mode_would_ignore(config, inputs):
    context = SimpleNamespace(run_worker=Mock(), submit_job=Mock())
    for skill, handler in [('healer', 'enumerate_analogs'), ('healer-api', 'enumerate')]:
        with pytest.raises(ValueError, match='Arguments do not apply'):
            getattr(module(skill, 'operations'), handler)({'starting_smiles': 'CCO', **inputs}, context)
    context.run_worker.assert_not_called()
    context.submit_job.assert_not_called()


def test_local_settings_reach_engine_and_provenance_even_if_file_changes(config, monkeypatch):
    pd = pytest.importorskip('pandas')
    pytest.importorskip('healer')
    from sable_runtime import healer_engine

    change(config, 'defaults', 'stock', 'custom-stock')
    change(config, 'defaults', 'max_evals_per_comp', 123456)
    change(config, 'defaults', 'max_products_per_comp', 11)
    change(config, 'defaults', 'shuffle_bb_order', True)
    change(config, 'defaults', 'sim_threshold', 0.65)
    change(config, 'defaults', 'randomize_compositions', False)
    change(config, 'defaults', 'retro_tree_depth', 3)
    change(config, 'defaults', 'min_frag_size', 2)
    change(config, 'local', 'min_similarity', 0.7)
    change(config, 'defaults', 'site_rules', {'MW': [100, 400]})
    backend = Mock()
    backend.get_results.side_effect = lambda **kw: pd.DataFrame([
        {'Product': 'CCN', 'Similarity_to_query': 0.65},
        {'Product': 'CCCO', 'Similarity_to_query': 0.8},
    ])
    constructor = Mock(return_value=backend)
    monkeypatch.setattr(healer_engine, 'create_enumerator', constructor)

    def run(worker, payload):
        config.unlink()  # The worker must use only the already resolved payload.
        return module('healer', 'worker').run(payload)

    result = module('healer', 'operations').enumerate_analogs(
        {'starting_smiles': 'CCO', 'seed': 9, 'custom_sites': [[0, 1]]}, SimpleNamespace(run_worker=run))
    assert [c['smiles'] for c in result['candidates']] == ['CCCO']
    assert result['provenance']['stock'] == 'custom-stock'
    assert result['provenance']['max_evals_per_comp'] == 123456
    assert constructor.call_args.kwargs['sim_threshold'] == 0.65
    assert constructor.call_args.kwargs['shuffle_bb_order'] is True
    assert constructor.call_args.kwargs['site_rules'] == {'MW': [100, 400]}
    backend.enumerate.assert_called_once_with(optimizer=None, max_total_products=8000, max_evals_per_comp=123456, max_products_per_comp=11)
    backend.set_query_mol.assert_called_once_with(query_mol='CCO', n_compositions=100,
        randomize_compositions=False, random_seed=9, custom_split_sites=[[(0, 1)]], retro_tree_depth=3, min_frag_size=2)


def test_api_freezes_shared_search_settings_before_submission(config, monkeypatch):
    remote = module('healer-api', 'remote')
    operations = module('healer-api', 'operations')
    change(config, 'defaults', 'max_total_products', 6000)
    change(config, 'defaults', 'stock', 'shared-stock')
    change(config, 'defaults', 'max_evals_per_comp', 99)
    context = SimpleNamespace(submit_job=Mock(), service=SimpleNamespace(endpoint='https://healer.example'))
    operations.enumerate({'starting_smiles': 'CCO'}, context)
    payload = context.submit_job.call_args.args[1]
    assert payload['stock'] == 'shared-stock' and payload['max_total_products'] == 6000
    assert 'local' not in payload and payload['max_evals_per_comp'] == 99
    config.unlink()
    request = Mock(return_value={'job_id': 'job-1', 'status': 'submitted'})
    monkeypatch.setattr(remote, '_request', request)
    remote.submit(payload, context)
    assert request.call_args.kwargs['json'] == {
        'molecule': 'CCO', 'bb_source': 'shared-stock', 'reaction_tags': ['all'],
        'max_total_products': 6000, 'n_compositions': 100, 'max_bbs_per_frag': 10,
        'max_evals_per_comp': 99, 'max_products_per_comp': None, 'shuffle_bb_order': False,
        'sim_threshold': 0.5, 'randomize_compositions': True, 'random_seed': 42,
        'retro_tree_depth': 2, 'min_frag_size': 3, 'custom_sites': None, 'use_fragment_healer': False}
    request.return_value = {'job_id': 'job-1', 'status': 'success', 'result': {'complete': [{'Product': 'CCN'}]}}
    result = remote.poll('job-1', payload, context)['result']
    assert result['provenance']['max_total_products'] == 6000
    assert result['provenance']['seed_sent'] is True
    assert result['provenance']['seed_applied'] is None
    assert result['provenance']['requested_parameters']['max_evals_per_comp'] == 99
    assert result['provenance']['effective_parameters'] is None
    assert 'local' not in result['provenance']


def test_availability_checks_the_same_stock_as_execution(config, monkeypatch):
    domain = pytest.importorskip('healer.domain')
    change(config, 'defaults', 'stock', 'configured-stock')
    probe = Mock()
    monkeypatch.setattr(domain, 'resolve_bb_path', probe)
    assert module('healer', 'availability').available() is True
    probe.assert_called_once_with('configured-stock')
    assert healer_settings({})['stock'] == 'configured-stock'
