"""HEALER scientific parity, count accounting, and failure handling."""
from hashlib import sha256
from pathlib import Path
import importlib.util
import json

import pytest

pytest.importorskip('healer')
import pandas as pd

from sable_runtime import healer_engine
from sable_runtime.enumeration import healer_settings
from sable_runtime.local_worker import run_snapshot, run_worker
from sable_runtime.registry import SkillRegistry

SKILL = Path(__file__).resolve().parents[2] / 'skills' / 'healer'
FIXTURES = Path(__file__).with_name('fixtures')
# Captured twice from the unchanged 1.2.0 worker before extraction. The fixture
# records library versions; refresh deliberately when upgrading scientific data.
BASELINE = json.loads((FIXTURES / 'healer_baseline.json').read_text())
CASES = {case['name']: case for case in BASELINE['cases']}


def current_payload(payload):
    return {**healer_settings(payload, local=True), **payload}


def summarize(output):
    rows = output['rows']
    return {**{key: value for key, value in output.items() if key != 'rows'},
            'row_count': len(rows),
            'rows_digest': sha256(json.dumps(rows, sort_keys=True, separators=(',', ':')).encode()).hexdigest()}


@pytest.fixture(scope='module')
def skill():
    registry = SkillRegistry()
    registry.install(SKILL)
    return registry.get('healer', '1.4.0')


@pytest.mark.parametrize('name', CASES)
def test_real_worker_matches_pre_extraction_results_and_reaction_rows(skill, name):
    case = CASES[name]
    output = run_worker(skill, 'compute', current_payload(case['payload']))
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
    output = run_snapshot(entry, guard + skill.files[entry.file], current_payload(CASES['molecule']['payload']))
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
    output = load_worker().run(current_payload(payload))
    assert output['products'] == products
    assert output['source_count'] == 4
    assert output['backend_filtered_count'] == filtered
    assert output['rows'] == json.loads(backend.rows.head(cap).to_json(orient='records'))
    assert backend.limits['max_total_products'] == cap


def test_empty_filtered_result_keeps_source_counts(monkeypatch):
    backend = RecordedEnumerator()
    backend.rows['Similarity_to_query'] = 0.1
    monkeypatch.setattr(healer_engine, 'create_enumerator', lambda **kwargs: backend)
    payload = {**CASES['molecule']['payload'], 'stock': 'US_stock'}
    output = load_worker().run(current_payload(payload))
    assert output['products'] == output['rows'] == []
    assert output['source_count'] == output['backend_filtered_count'] == 4


def test_engine_errors_propagate_to_worker(monkeypatch):
    backend = RecordedEnumerator()
    def reject(**kwargs):
        raise ValueError('invalid query')
    backend.set_query_mol = reject
    monkeypatch.setattr(healer_engine, 'create_enumerator', lambda **kwargs: backend)
    with pytest.raises(ValueError, match='invalid query'):
        load_worker().run(current_payload(CASES['molecule']['payload']))
