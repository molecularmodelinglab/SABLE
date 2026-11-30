"""Offline tests for paired Boltz jobs, collection and the BayBE measurement contract."""
import json
from types import SimpleNamespace

import pytest
from sable_runtime.contracts import Action, Budget
from sable_runtime.executor import Executor, ServiceBinding
from sable_runtime.jobs import JobManager
from sable_runtime.ledger import Ledger
from sable_runtime.registry import SkillRegistry
from sable_runtime.skill_validation import validate_package
from test_remote_skills import ROOT, module


TARGET = [{'sequence': 'MACK', 'chain_id': 'A'}]
OFF_TARGET = [{'sequence': 'MAGK', 'chain_id': 'A'}]
MOLECULE = {'id': 'm1', 'smiles': 'CCO'}
OBJECTIVES = [{'name': 'binding_affinity', 'mode': 'MIN'},
              {'name': 'boltz_selectivity_log10', 'mode': 'MAX'}]


@pytest.mark.parametrize('name', ['boltz-selectivity', 'baybe'])
def test_package(name):
    assert validate_package(ROOT / name).manifest.id == name


def native(scope, affinity, molecule=MOLECULE):
    return {'kind': 'boltz_prediction', 'provider': 'self_hosted', 'protein_scope_id': scope,
            'measurement': {**molecule, 'metrics': {'affinity': affinity}}}


def compare(target, off_target):
    return module('boltz-selectivity', 'operations').compare(
        {'target_action_id': 'on', 'off_target_action_id': 'off'},
        SimpleNamespace(results={'on': target, 'off': off_target}))


@pytest.mark.parametrize('on,off,delta', [(-2, 0, 2), (0, -2, -2), (-1, -1, 0)])
def test_signed_difference(on, off, delta):
    row = compare(native('on', on), native('off', off, {**MOLECULE, 'smiles':'OCC'}))['measurement']
    assert (row['target_affinity'], row['off_target_affinity'], row['boltz_selectivity_log10']) == (on, off, delta)


@pytest.mark.parametrize('other', [
    native('on', 0), native('off', float('nan')), native('off', True),
    native('off', 0, {**MOLECULE, 'id':'m2'}), native('off', 0, {**MOLECULE, 'smiles':'CCN'}),
    {'kind':'remote_job'}, {**native('off', 0), 'provider':'platform'},
])
def test_invalid_comparison(other):
    with pytest.raises(ValueError):
        compare(native('on', -2), other)


def reference(target, off_target):
    return {'target_action_id': target, 'off_target_action_id': off_target}


def test_collection_checks_identity_completeness_and_provenance():
    collect = module('boltz-selectivity', 'operations').collect
    second = {'id':'m2','smiles':'CCN'}
    results = {'lib':{'kind':'candidate_library','candidates':[MOLECULE,second]},
               't1': native('a', -2), 'o1': native('b', 0),
               't2': native('a', -3, second), 'o2': native('b', -1, second)}
    refs = [reference('t1','o1'), reference('t2','o2')]
    context = SimpleNamespace(results=results)
    def batch(pairs):
        return collect({'source_action_id':'lib', 'pairs':pairs}, context)
    for invalid in ([refs[0]], [refs[0], refs[0]], [refs[0], reference('o2','t2')],
                    [refs[0],reference('t2','missing')], [reference('t1','o2'),reference('t2','o1')]):
        with pytest.raises(ValueError):
            batch(invalid)
    report = batch(refs[::-1])
    results['scores'] = report
    assert [row['id'] for row in report['measurements']] == ['m1','m2']
    assert report['measurements'][0]['target_action_id'] == 't1'
    with pytest.raises(ValueError, match='same protein target'):
        batch([reference('o1','t1'), reference('o2','t2')])
    results['t1']['library_action_id'] = 'different'
    with pytest.raises(ValueError, match='different library'):
        batch(refs)
    del results['t1']['library_action_id']
    results['lib']['candidates'] = [{**MOLECULE,'smiles':'CCF'}, second]
    with pytest.raises(ValueError, match='candidate structure'):
        batch(refs)


@pytest.mark.parametrize('capacity', [1, 4])
def test_queue_to_second_recommendation(tmp_path, monkeypatch, capacity):
    monkeypatch.setenv('SABLE_PROVIDER_JOB_LIMITS', json.dumps({'boltz': capacity}))
    monkeypatch.setenv('SABLE_MAX_USER_JOBS', '4')
    registry = SkillRegistry()
    installed = {}
    for name in ('boltz', 'boltz-selectivity', 'baybe'):
        registry.install(ROOT / name)
        installed[name] = validate_package(ROOT / name)
    ledger = Ledger(tmp_path / 'campaign.sqlite')
    ledger.create_campaign('campaign', 'owner', Budget(max_actions=30, max_units=100))
    clock = [1000]
    jobs = JobManager(ledger, registry, services={'boltz':ServiceBinding('https://provider.invalid')},
                      clock=lambda: clock[0])
    grants = {(name, skill.manifest.version, op.id) for name, skill in installed.items() for op in skill.manifest.operations}
    executor = Executor(registry, ledger, grants={'owner':grants}, jobs=jobs)
    candidates = [MOLECULE, {'id':'m2','smiles':'CCN'}, {'id':'m3','smiles':'CCC'}]
    ledger.claim(SimpleNamespace(campaign_id='campaign', action_id='library'), 'owner', 'library', 1, {})
    ledger.finish(SimpleNamespace(campaign_id='campaign', action_id='library'), 'owner', 'succeeded',
                  {'kind':'candidate_library','candidates':candidates,
                   'constraints':{'scaffold_smarts':None,'property_filters':[]},'starting_smiles':'CO'})

    def execute(name, operation, action_id, inputs):
        skill = installed[name]
        return executor.execute(Action(campaign_id='campaign', action_id=action_id, skill_id=name,
                                skill_version=skill.manifest.version, skill_digest=skill.digest,
                                operation_id=operation, inputs=inputs), owner='owner')

    remote = module('boltz')
    scores = {}
    def provider(ctx, method, path, **options):
        if method == 'POST':
            assert path == '/submit_yaml_text'
            document = json.loads(options['json']['yaml_text'])
            protein, ligand = document['sequences']
            assert document['properties'][0]['affinity']['binder'] == ligand['ligand']['id']
            remote_id = 'job-' + str(len(scores))
            base = -2 if protein['protein']['sequence'] == 'MACK' else 0
            scores[remote_id] = base + (ligand['ligand']['smiles'] == 'CCN')
            return {'job_id':remote_id}
        return {'status':'completed','affinity':{'affinity_pred_value':scores[path.split('/')[-1]]}}
    monkeypatch.setattr(remote, '_request', provider)
    monkeypatch.setattr(registry, 'remote_handler', lambda skill, job, phase: getattr(remote, getattr(job, phase)))
    import importlib.metadata
    actual_version = importlib.metadata.version
    monkeypatch.setattr(importlib.metadata, 'version', lambda name: 'fixture' if name == 'baybe' else actual_version(name))
    calls = []
    def worker(skill, name, payload):
        calls.append(payload)
        seen = {row['Molecule_ID'] for row in payload['measurements']}
        return {'recommended_ids':[key for key in payload['search_space'] if key not in seen][:payload['batch_size']]}
    monkeypatch.setattr('sable_runtime.executor.run_worker', worker)
    options = {'library_action_id':'library','measurement_action_ids':[],'targets':OBJECTIVES,
               'strategy':'pareto','max_rounds':2,'batch_size':2}
    first = execute('baybe', 'recommend', 'first', options)
    assert first['candidates'] == candidates[:2]
    ids, pairs = [], []
    for molecule in first['candidates']:
        refs = {}
        for role, proteins in [('target', TARGET), ('off_target', OFF_TARGET)]:
            action_id = role + '-' + molecule['id']
            inputs = {'molecule':molecule, 'proteins':proteins}
            receipt = execute('boltz','predict',action_id,inputs)
            assert receipt == execute('boltz','predict',action_id,inputs)
            ids.append(receipt['job_id'])
            refs[role + '_action_id'] = action_id
        pairs.append(refs)
    assert len(set(ids)) == 4
    for job_id in ids:
        jobs.drive('campaign', job_id, 'owner')
    assert len(scores) == capacity
    for _ in range(8):
        clock[0] += 20
        for job_id in reversed(ids):
            if next(row['status'] for row in jobs.list('campaign','owner') if row['id'] == job_id) != 'succeeded':
                jobs.drive('campaign', job_id, 'owner')
        if all(row['status'] == 'succeeded' for row in jobs.list('campaign','owner')):
            break
    assert len(scores) == 4
    report = execute('boltz-selectivity', 'collect', 'collected', {'source_action_id':'first', 'pairs':pairs[::-1]})
    assert [(r['target_affinity'], r['off_target_affinity'], r['boltz_selectivity_log10'])
            for r in report['measurements']] == [(-2, 0, 2), (-1, 1, 2)]
    options['measurement_action_ids'] = ['collected']
    second = execute('baybe', 'recommend', 'second', options)
    assert second['candidates'] == candidates[2:]
    assert calls[-1]['measurements'] == [{'Molecule_ID':'m1','binding_affinity':-2,'boltz_selectivity_log10':2},
                                         {'Molecule_ID':'m2','binding_affinity':-1,'boltz_selectivity_log10':2}]
    ranked = execute('baybe','rank','rank', {k:options[k] for k in ('library_action_id','measurement_action_ids','targets','strategy')})
    assert ranked['evaluated_candidates'] == 2
