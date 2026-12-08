"""Scientific regression and compatibility checks for the extracted BayBE engine."""
from copy import deepcopy
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
import json
import shutil

import pytest

pytest.importorskip('baybe')

from sable_runtime.local_worker import run_snapshot, run_worker
from sable_runtime.registry import SkillRegistry
from sable_runtime.skill_store import SkillStore

SKILL = Path(__file__).resolve().parents[2] / 'skills' / 'baybe'
LEGACY_WORKER = Path(__file__).with_name('fixtures') / 'baybe_worker_1_2_0.py'

# Captured from the unmodified 1.2.0 worker before extraction, independently of
# the shared engine: BayBE 0.14.1, BoTorch 0.18.1, Torch 2.8.0+cpu, RDKit 2026.3.5.
# Refresh these deliberately when upgrading the scientific dependency image.
EXPECTED = {
    'single_initial': ['m1', 'm5'],
    'single_measured': ['m5', 'm6'],
    'pareto_initial': ['m1', 'm5'],
    'pareto_measured': ['m5', 'm6'],
    'desirability_initial': ['m1', 'm5'],
    'desirability_measured': ['m5', 'm6'],
    'single_min': ['m3', 'm6'],
    'single_match': ['m2', 'm5'],
}


def scenarios():
    smiles = ['CCO', 'CCCO', 'CCCCO', 'CCN', 'CCCN', 'CCCCN', 'CCOC', 'CCOCC']
    base = {'batch_size': 2, 'search_space': {f'm{i}': s for i, s in enumerate(smiles)},
            'measurements': [], 'seed': 42}
    targets = [{'name': 'qed', 'mode': 'MAX', 'bounds': [0, 1], 'weight': 2},
               {'name': 'molecular_weight', 'mode': 'MIN', 'bounds': [20, 200], 'weight': 1}]
    rows = [{'Molecule_ID': f'm{i}', 'qed': 0.2 + 0.1 * i, 'molecular_weight': 40 + 10 * i}
            for i in range(3)]
    cases = {}
    for strategy in ('single', 'pareto', 'desirability'):
        for measured in (False, True):
            payload = deepcopy(base)
            payload.update(strategy=strategy, targets=deepcopy(targets[:1] if strategy == 'single' else targets),
                           measurements=deepcopy(rows) if measured else [])
            cases[strategy + ('_measured' if measured else '_initial')] = payload
    for mode in ('MIN', 'MATCH'):
        payload = deepcopy(base)
        payload.update(strategy='single', targets=[{'name': 'qed', 'mode': mode, 'bounds': [0, 1]}],
                       measurements=deepcopy(rows))
        cases['single_' + mode.lower()] = payload
    return cases


@pytest.fixture(scope='module')
def skill():
    registry = SkillRegistry()
    registry.install(SKILL)
    return registry.get('baybe', '1.3.0')


@pytest.mark.parametrize('name', EXPECTED)
def test_seeded_worker_matches_pre_extraction_recommendations(skill, name):
    output = run_worker(skill, 'compute', scenarios()[name])
    assert output == {'recommended_ids': EXPECTED[name], 'version': '0.14.1'}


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
    output = run_snapshot(entry, guard + skill.files[entry.file], scenarios()['single_initial'])
    assert output['recommended_ids'] == EXPECTED['single_initial']


def test_engine_and_legacy_adapter_preserve_error_contracts():
    from sable_runtime.baybe_engine import recommend_molecules
    from tools.baybe_optimizer_tool import BayBEOptimizerTool
    from schemas.errors import ToolError
    from schemas.tool_schemas import BORecommendationRequest

    arguments = {'targets': [{'name': 'qed', 'mode': 'MAX', 'bounds': [1, 0]}],
                 'batch_size': 1, 'encoding': 'ECFP', 'search_space': {'one': 'CCO', 'two': 'CCN'},
                 'normalize_targets': True}
    with pytest.raises(ValueError, match='increasing bounds'):
        recommend_molecules(**arguments)
    adapter = BayBEOptimizerTool()
    assert adapter._run(**arguments) == (
        'Error during Bayesian Optimization process: Normalized targets require increasing bounds')
    request = BORecommendationRequest(
        targets=[{'name': 'qed', 'mode': 'MAX'}], batch_size=1, encoding='ECFP',
        search_space={'one': 'not a SMILES'})
    with pytest.raises(ToolError) as failure:
        adapter.recommend(request)
    assert failure.value.code == 'OPTIMIZER_FAILED'
    assert failure.value.tool == 'baybe'


def test_legacy_target_objects_custom_ids_and_structured_result():
    from baybe.utils.random import temporary_seed
    from tools.baybe_optimizer_tool import BayBEOptimizerTool
    from schemas.tool_schemas import BORecommendationRequest

    class Mode(Enum):
        MINIMIZE = 'OptimizationMode.MINIMIZE'

    payload = scenarios()['single_min']
    target = SimpleNamespace(name='qed', mode=Mode.MINIMIZE, bounds=[0, 1],
                             transformation='legacy', weight=1)
    rows = [{'candidate': row['Molecule_ID'], 'qed': row['qed']} for row in payload['measurements']]
    adapter = BayBEOptimizerTool()
    with temporary_seed(42):
        ids = adapter._run(targets=[target], batch_size=2, encoding='ECFP',
                           search_space=payload['search_space'], search_space_id_column='candidate',
                           measurement_data=rows)
    assert isinstance(ids, list) and len(set(ids)) == 2
    assert not set(ids) & {'m0', 'm1', 'm2'}
    assert target.transformation is None
    request = BORecommendationRequest(
        targets=payload['targets'], batch_size=2, encoding='ECFP',
        search_space=payload['search_space'], search_space_id_column='candidate', measurements=rows)
    with temporary_seed(42):
        result = adapter.recommend(request)
    assert result.recommended_ids == ids
    assert result.model_metrics == {'measurement_count': 3, 'search_space_size': 8}
    assert result.metadata['tool_id'] == 'baybe'


def test_skill_upgrade_keeps_pinned_legacy_worker_executable(tmp_path):
    legacy = tmp_path / 'legacy'
    shutil.copytree(SKILL, legacy)
    manifest = json.loads((legacy / 'manifest.json').read_text())
    manifest['version'] = '1.2.0'
    (legacy / 'manifest.json').write_text(json.dumps(manifest))
    (legacy / 'worker.py').write_bytes(LEGACY_WORKER.read_bytes())
    store = SkillStore(tmp_path / 'installed')
    old = store.install(legacy, activate=True)
    store.install(SKILL, activate=True)
    registry, allowed, selected = store.load()
    assert {('baybe', '1.2.0'), ('baybe', '1.3.0')} <= allowed
    assert selected == {('baybe', '1.3.0')}
    assert registry.get('baybe', '1.2.0').digest == old['digest']
    for version in ('1.2.0', '1.3.0'):
        output = run_worker(registry.get('baybe', version), 'compute', scenarios()['single_initial'])
        assert output['recommended_ids'] == EXPECTED['single_initial']
