"""Scientific regression and compatibility checks for the extracted BayBE engine."""
from copy import deepcopy
from enum import Enum
from pathlib import Path
from types import SimpleNamespace
from datetime import datetime, timezone
import json
import shutil

import pytest

pytest.importorskip('baybe')

from sable_runtime.local_worker import run_snapshot, run_worker
from sable_runtime.registry import SkillRegistry
from sable_runtime.skill_store import SkillStore

SKILL = Path(__file__).resolve().parents[2] / 'skills' / 'baybe'
LEGACY_WORKER = Path(__file__).with_name('fixtures') / 'baybe_worker_1_2_0.py'

# Captured directly from BayBE's API, independently of SABLE's engine:
# BayBE 0.15.2, BoTorch 0.18.1, Torch 2.8.0+cpu, RDKit 2026.3.5.
# Settings(random_seed=42), with measured/recommended/pending repeats disabled.
# The first eight cases use ECFP; the final case exercises the Mordred default.
EXPECTED = {
    'single_initial': ['m1', 'm5'],
    'single_measured': ['m5', 'm4'],
    'pareto_initial': ['m1', 'm5'],
    'pareto_measured': ['m3', 'm5'],
    'desirability_initial': ['m1', 'm5'],
    'desirability_measured': ['m5', 'm6'],
    'single_min': ['m3', 'm6'],
    'single_match': ['m5', 'm4'],
    'mordred_measured': ['m5', 'm7'],
}


def scenarios():
    smiles = ['CCO', 'CCCO', 'CCCCO', 'CCN', 'CCCN', 'CCCCN', 'CCOC', 'CCOCC']
    base = {'batch_size': 2, 'encoding': 'ECFP', 'search_space': {f'm{i}': s for i, s in enumerate(smiles)},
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
    cases['mordred_measured'] = deepcopy(cases['single_measured'])
    cases['mordred_measured'].pop('encoding')
    return cases


@pytest.fixture(scope='module')
def skill():
    registry = SkillRegistry()
    registry.install(SKILL)
    return registry.get('baybe', '1.4.0')


@pytest.mark.parametrize('name', EXPECTED)
def test_seeded_worker_recommendations_on_baybe_0152(skill, name):
    output = run_worker(skill, 'compute', scenarios()[name])
    assert output == {'recommended_ids': EXPECTED[name], 'version': '0.15.2'}
    measured = {row['Molecule_ID'] for row in scenarios()[name]['measurements']}
    assert not measured.intersection(output['recommended_ids'])


def test_worker_excludes_unmeasured_failed_candidates(skill):
    payload = scenarios()['single_measured']
    # m3 has no score: retain its chemical identity but never recommend it again.
    payload['active_ligand_ids'] = ['m4', 'm5']
    output = run_worker(skill, 'compute', payload)
    assert set(output['recommended_ids']) == {'m4', 'm5'}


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
    assert {('baybe', '1.2.0'), ('baybe', '1.4.0')} <= allowed
    assert selected == {('baybe', '1.4.0')}
    assert registry.get('baybe', '1.2.0').digest == old['digest']
    for version in ('1.2.0', '1.4.0'):
        output = run_worker(registry.get('baybe', version), 'compute', scenarios()['single_initial'])
        assert output['recommended_ids'] == EXPECTED['single_initial']


def test_multiobjective_defaults_to_pareto_over_one_ligand_parameter():
    from baybe.objectives import ParetoObjective
    from baybe.parameters import SubstanceParameter
    from baybe.parameters.enum import SubstanceEncoding
    from sable_runtime.baybe_engine import build_ligand_campaign

    payload = scenarios()['pareto_initial']
    targets = [{'name': 'qed', 'mode': 'MAX'}, {'name': 'molecular_weight', 'mode': 'MIN'}]
    campaign = build_ligand_campaign(targets=targets, search_space=payload['search_space'])
    parameter, = campaign.parameters
    assert isinstance(parameter, SubstanceParameter)
    assert parameter.data == payload['search_space']
    assert parameter.encoding == SubstanceEncoding.MORDRED
    assert isinstance(campaign.objective, ParetoObjective)
    assert [target.name for target in campaign.objective.targets] == ['qed', 'molecular_weight']
    assert [target.minimize for target in campaign.objective.targets] == [False, True]


def test_single_target_default_preserves_raw_measurements():
    import pandas as pd
    from baybe.objectives import SingleTargetObjective
    from sable_runtime.baybe_engine import build_ligand_campaign

    campaign = build_ligand_campaign(
        targets=[{'name': 'qed', 'mode': 'MAX'}], search_space=scenarios()['single_initial']['search_space'])
    assert isinstance(campaign.objective, SingleTargetObjective)
    values = pd.DataFrame({'qed': [0.2, 0.8]})
    pd.testing.assert_frame_equal(campaign.objective.transform(values), values)


def test_inactive_ligands_remain_training_data_and_are_never_recommended():
    from baybe.settings import Settings
    from sable_runtime.baybe_engine import build_ligand_campaign

    payload = scenarios()['single_measured']
    campaign = build_ligand_campaign(
        targets=payload['targets'], search_space=payload['search_space'],
        measurement_data=payload['measurements'], active_ligand_ids=['m3', 'm4'])
    assert set(campaign.measurements['Molecule_ID']) == {'m0', 'm1', 'm2'}
    parameter, = campaign.parameters
    assert set(parameter.values) == set(payload['search_space'])
    assert set(parameter.active_values) == {'m3', 'm4'}
    with Settings(random_seed=42):
        recommended = campaign.recommend(batch_size=2)
    assert set(recommended['Molecule_ID']) == {'m3', 'm4'}


def test_structured_adapter_honors_explicit_desirability(monkeypatch):
    from baybe.objectives import DesirabilityObjective
    from sable_runtime import baybe_engine
    from schemas.tool_schemas import BORecommendationRequest
    from tools.baybe_optimizer_tool import BayBEOptimizerTool

    monkeypatch.setenv('MULTI_OPT_TYPE', 'pareto')
    constructed = []
    original = baybe_engine.build_ligand_campaign
    def capture(**kwargs):
        campaign = original(**kwargs)
        constructed.append(campaign)
        return campaign
    monkeypatch.setattr(baybe_engine, 'build_ligand_campaign', capture)
    payload = scenarios()['desirability_initial']
    request = BORecommendationRequest(
        targets=payload['targets'], search_space=payload['search_space'],
        optimizer_strategy='desirability', encoding='ECFP', batch_size=2)
    result = BayBEOptimizerTool().recommend(request)
    assert len(result.recommended_ids) == 2
    assert result.metadata['optimizer_strategy'] == 'desirability'
    assert isinstance(constructed[0].objective, DesirabilityObjective)
    assert constructed[0].objective.require_normalization is True
    request.optimizer_strategy = None
    assert BayBEOptimizerTool().recommend(request).metadata['optimizer_strategy'] == 'pareto'


def test_sable_pareto_front_matches_baybe_with_mixed_directions():
    import pandas as pd
    from sable_runtime.baybe_engine import build_ligand_campaign
    from utils.objective_ranking import rank_experimental_results

    targets = [{'name': 'qed', 'mode': 'MAX'}, {'name': 'molecular_weight', 'mode': 'MIN'}]
    search_space = dict(list(scenarios()['pareto_initial']['search_space'].items())[:4])
    campaign = build_ligand_campaign(targets=targets, search_space=search_space)
    values = pd.DataFrame({'qed': [0.1, 0.3, 0.5, 0.9], 'molecular_weight': [90., 20., 60., 50.]},
                          index=list(search_space))
    mask = campaign.objective.identify_non_dominated_configurations(values)
    results = [SimpleNamespace(molecule_id=identity, smiles=search_space[identity], iteration=0,
                               timestamp=datetime.now(timezone.utc), metadata={}, properties=row.to_dict())
               for identity, row in values.iterrows()]
    report = rank_experimental_results(
        [SimpleNamespace(**t, bounds=None, weight=1) for t in targets], results, 'pareto')
    front = {row['molecule_id'] for row in report['rankings'] if row['pareto_front'] == 1}
    assert front == set(values.index[mask]) == {'m1', 'm3'}
    assert all(row['aggregate_score'] is None for row in report['rankings'])


def test_invalid_multiobjective_strategy_cannot_fall_through_to_scalarization():
    from sable_runtime.baybe_engine import build_ligand_campaign
    payload = scenarios()['pareto_initial']
    for strategy in ('single', 'typo'):
        with pytest.raises(ValueError, match='strategy'):
            build_ligand_campaign(targets=payload['targets'], search_space=payload['search_space'],
                                   optimizer_strategy=strategy)
