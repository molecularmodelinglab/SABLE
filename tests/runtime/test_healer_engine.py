"""HEALER scientific parity, count accounting, and legacy compatibility."""
from hashlib import sha256
from pathlib import Path
import importlib.util
import json
import shutil

import pytest

pytest.importorskip('healer')
import pandas as pd

from sable_runtime import healer_engine
from sable_runtime.local_worker import run_snapshot, run_worker
from sable_runtime.registry import SkillRegistry
from sable_runtime.skill_store import SkillStore

SKILL = Path(__file__).resolve().parents[2] / 'skills' / 'healer'
FIXTURES = Path(__file__).with_name('fixtures')
# Captured twice from the unchanged 1.2.0 worker before extraction. The fixture
# records library versions; refresh deliberately when upgrading scientific data.
BASELINE = json.loads((FIXTURES / 'healer_baseline.json').read_text())
CASES = {case['name']: case for case in BASELINE['cases']}


def summarize(output):
    rows = output['rows']
    return {**{key: value for key, value in output.items() if key != 'rows'},
            'row_count': len(rows),
            'rows_digest': sha256(json.dumps(rows, sort_keys=True, separators=(',', ':')).encode()).hexdigest()}


@pytest.fixture(scope='module')
def skill():
    registry = SkillRegistry()
    registry.install(SKILL)
    return registry.get('healer', '1.2.1')


@pytest.mark.parametrize('name', CASES)
def test_real_worker_matches_pre_extraction_results_and_reaction_rows(skill, name):
    case = CASES[name]
    output = run_worker(skill, 'compute', case['payload'])
    assert summarize(output) == case['expected']
    assert len(output['products']) <= case['payload']['max_total_products']


def test_worker_executes_without_legacy_tools_schemas_or_langchain(skill):
    guard = b'''
import importlib.abc
import sys
class BlockLegacyImports(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in {'tools', 'schemas', 'langchain', 'langchain_core'}:
            raise AssertionError('Legacy dependency imported: ' + fullname)
sys.meta_path.insert(0, BlockLegacyImports())
'''
    entry = skill.manifest.workers['compute']
    output = run_snapshot(entry, guard + skill.files[entry.file], CASES['molecule']['payload'])
    assert summarize(output) == CASES['molecule']['expected']


class RecordedEnumerator:
    """Backend records with duplicates and both sides of the similarity cutoff."""
    def __init__(self):
        self.rows = pd.DataFrame([
            {'Product': 'CCO', 'Similarity_to_query': 0.25},
            {'Product': 'CCO', 'Similarity_to_query': 0.9},
            {'Product': 'CCN', 'Similarity_to_query': 0.249},
            {'Product': 'CCC', 'Similarity_to_query': 0.8},
        ])

    def set_query_mol(self, **kwargs):
        self.query = kwargs

    def enumerate(self, **kwargs):
        self.limits = kwargs

    def get_results(self, **kwargs):
        return self.rows.copy()


def load_worker():
    spec = importlib.util.spec_from_file_location('healer_worker', SKILL / 'worker.py')
    worker = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(worker)
    return worker


@pytest.mark.parametrize('stock,cap,products,filtered', [
    ('US_stock', 8, ['CCO', 'CCC'], 2),
    ('test', 8, ['CCO', 'CCN', 'CCC'], 1),
    ('test', 2, ['CCO', 'CCN'], 1),
])
def test_duplicate_filter_and_cap_accounting(monkeypatch, stock, cap, products, filtered):
    backend = RecordedEnumerator()
    monkeypatch.setattr(healer_engine, 'create_enumerator', lambda **kwargs: backend)
    payload = {**CASES['molecule']['payload'], 'stock': stock, 'max_total_products': cap}
    output = load_worker().run(payload)
    assert output['products'] == products
    assert output['source_count'] == 4
    assert output['backend_filtered_count'] == filtered
    assert output['rows'] == json.loads(backend.rows.head(cap).to_json(orient='records'))
    assert backend.limits['max_total_products'] == cap


def test_empty_filtered_result_and_legacy_error_contract(monkeypatch):
    from schemas.errors import ToolError
    from schemas.tool_schemas import EnumerationRequest
    from tools import healer_enumerator_tool as legacy

    backend = RecordedEnumerator()
    backend.rows['Similarity_to_query'] = 0.1
    monkeypatch.setattr(healer_engine, 'create_enumerator', lambda **kwargs: backend)
    monkeypatch.setattr(legacy, 'create_enumerator', lambda **kwargs: backend)
    payload = {**CASES['molecule']['payload'], 'stock': 'US_stock'}
    output = load_worker().run(payload)
    assert output['products'] == output['rows'] == []
    assert output['source_count'] == output['backend_filtered_count'] == 4
    adapter = legacy.HealerEnumeratorTool(execution_mode='internal', bb_source='US_stock')
    assert adapter._enumerator is backend
    assert adapter._run(molecule='CCO') == 'No molecules were generated that met the criteria.'
    with pytest.raises(ToolError) as failure:
        adapter.enumerate(EnumerationRequest(starting_smiles='CCO'))
    assert failure.value.code == 'ENUMERATOR_FAILED'


def test_legacy_internal_options_and_structured_result(monkeypatch):
    from schemas.tool_schemas import EnumerationRequest
    from tools import healer_enumerator_tool as legacy

    backend = RecordedEnumerator()
    monkeypatch.setattr(legacy, 'create_enumerator', lambda **kwargs: backend)
    adapter = legacy.HealerEnumeratorTool(execution_mode='internal', bb_source='US_stock', max_total_products=7)
    assert adapter._run(molecule='CCO', n_compositions=4, random_seed=9,
                        randomize_compositions=False, custom_split_sites=[(1, 2)],
                        retro_tree_depth=3, min_frag_size=2, max_evals_per_comp=123) == {'mol_0': 'CCO', 'mol_1': 'CCC'}
    assert backend.query == {'query_mol': 'CCO', 'n_compositions': 4, 'random_seed': 9,
                             'randomize_compositions': False, 'custom_split_sites': [(1, 2)],
                             'retro_tree_depth': 3, 'min_frag_size': 2}
    assert backend.limits == {'optimizer': None, 'max_total_products': 7, 'max_evals_per_comp': 123}
    result = adapter.enumerate(EnumerationRequest(starting_smiles='CCO', max_molecules=5))
    assert result.count == 2 and result.molecules == {'mol_0': 'CCO', 'mol_1': 'CCC'}
    assert backend.query['n_compositions'] == 5
    assert result.metadata == {'tool_id': 'healer', 'healer_mode': 'MoleculeHEALER',
                               'starting_smiles': 'CCO', 'execution_mode': 'internal'}


def test_engine_errors_are_translated_only_by_legacy_adapter(monkeypatch):
    from schemas.errors import ToolError
    from tools import healer_enumerator_tool as legacy

    backend = RecordedEnumerator()
    def reject(**kwargs):
        raise ValueError('invalid query')
    backend.set_query_mol = reject
    with pytest.raises(ValueError, match='invalid query'):
        healer_engine.enumerate_molecules(backend, healer_mode='MoleculeHEALER', bb_source='test', molecule='invalid')
    monkeypatch.setattr(legacy, 'create_enumerator', lambda **kwargs: backend)
    adapter = legacy.HealerEnumeratorTool(execution_mode='internal', bb_source='test')
    with pytest.raises(ToolError, match='Error in HealerEnumeratorTool: invalid query') as failure:
        adapter._run(molecule='invalid')
    assert failure.value.code == 'EXCEPTION' and failure.value.tool == 'healer'


def test_upgrade_preserves_pinned_worker_and_private_enumerator_access(tmp_path):
    legacy = tmp_path / 'legacy'
    shutil.copytree(SKILL, legacy)
    manifest = json.loads((legacy / 'manifest.json').read_text())
    manifest['version'] = '1.2.0'
    (legacy / 'manifest.json').write_text(json.dumps(manifest))
    (legacy / 'worker.py').write_bytes((FIXTURES / 'healer_worker_1_2_0.py').read_bytes())
    store = SkillStore(tmp_path / 'installed')
    old = store.install(legacy, activate=True)
    store.install(SKILL, activate=True)
    registry, allowed, selected = store.load()
    assert {('healer', '1.2.0'), ('healer', '1.2.1')} <= allowed
    assert selected == {('healer', '1.2.1')}
    assert registry.get('healer', '1.2.0').digest == old['digest']
    for version in ('1.2.0', '1.2.1'):
        output = run_worker(registry.get('healer', version), 'compute', CASES['molecule']['payload'])
        assert summarize(output) == CASES['molecule']['expected']
