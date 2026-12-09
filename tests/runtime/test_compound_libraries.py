"""Imported search spaces: bounded ingestion, recovery, ownership and real scoring."""
import gzip
import io
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient
import pytest
from rdkit import Chem

from sable_runtime.campaigns import CampaignService
from sable_runtime.contracts import Action
from sable_runtime.executor import Executor
from sable_runtime.libraries import LibraryConflict, LibraryStore
from sable_runtime.ledger import Ledger
from sable_runtime.registry import SkillRegistry
from server.routers.libraries import make_router
from server.routers.agent_campaigns import make_router as campaign_router


@pytest.fixture
def service(tmp_path, monkeypatch):
    monkeypatch.setenv('SABLE_LIBRARY_DIR', str(tmp_path / 'sources'))
    registry = SkillRegistry()
    for name in ('baybe', 'rdkit-descriptors'):
        registry.install(Path(__file__).resolve().parents[2] / 'skills' / name)
    return CampaignService(Ledger(tmp_path / 'library.sqlite'), registry, set(registry._skills))


def upload(store, content=b'CCO ethanol\nCCN amine\nCCCO alcohol\n', filename='compounds.smi'):
    row = store.create('alice', 'Source compounds', filename, len(content))
    store.upload(row['id'], 'alice', 0, content)
    store.complete(row['id'], 'alice')
    return row['id']


def ready(service, content=b'CCO ethanol\nCCN amine\nCCCO alcohol\n', filename='compounds.smi'):
    identity = upload(service.libraries, content, filename)
    assert service.libraries.drive_one()
    assert service.libraries.get(identity, 'alice')['status'] == 'ready'
    return identity


def test_csv_identity_duplicates_invalid_records_and_reuse(service):
    identity = ready(service, b'Enamine_ID,SMILES,Price\nZ1,CCO,4\nZ2,OCC,5\nZ3,C[C@H](O)F,7\nZ4,C[C@@H](O)F,8\nZ5,invalid,9\nZ6,CCO.O,3\n', 'enamine.csv')
    store = service.libraries
    info = store.get(identity, 'alice')
    assert (info['processed'], info['candidate_count'], info['duplicate_count'], info['invalid_count']) == (6, 3, 1, 2)
    assert len(info['sha256']) == 64 and info['rdkit_version']
    records = store.page(identity, 'alice', records=True)['items']
    assert [r['source_id'] for r in records] == ['Z1', 'Z2', 'Z3', 'Z4', 'Z5', 'Z6']
    assert records[0]['candidate_id'] == records[1]['candidate_id']
    assert records[2]['candidate_id'] != records[3]['candidate_id']
    assert records[0]['properties']['Price'] == '4'
    first = service.create('alice', 'Minimize molecular weight', identity)
    second = service.create('alice', 'Maximize QED', identity)
    for campaign in (first, second):
        reference = campaign['results']['imported-library']
        assert 'candidates' not in reference
        assert reference['source_candidate_count'] == reference['candidate_count'] == 3
        assert len(store.hydrate(reference, 'alice')['candidates']) == 3
    service.delete(first['id'], 'alice')
    assert store.get(identity, 'alice')['status'] == 'ready'


def test_compressed_sdf_preserves_properties_and_recovers_after_bad_record(service):
    buffer = io.StringIO()
    writer = Chem.SDWriter(buffer)
    for smiles, identity in [('CCO', 'ENA-1'), ('CCN', 'ENA-2')]:
        molecule = Chem.MolFromSmiles(smiles)
        molecule.SetProp('_Name', identity)
        molecule.SetProp('stock', 'in stock')
        molecule.SetProp('catalog_number', '000123')
        writer.write(molecule)
    writer.close()
    content = buffer.getvalue().replace('$$$$\n', '$$$$\nmalformed\n$$$$\n', 1)
    identity = ready(service, gzip.compress((content + '\n\n').encode()), 'enamine.sdf.gz')
    store = service.libraries
    info = store.get(identity, 'alice')
    assert info['candidate_count'] == 2 and info['invalid_count'] == 1
    records = store.page(identity, 'alice', records=True)['items']
    assert records[0]['source_id'] == 'ENA-1'
    assert records[0]['properties']['stock'] == 'in stock'
    assert records[0]['properties']['catalog_number'] == '000123'
    assert records[1]['error'] == 'invalid_sdf_record'
    assert records[2]['source_id'] == 'ENA-2'


def test_upload_resumption_and_idempotency_after_uncommitted_file_write(service):
    store = service.libraries
    identity = store.create('alice', 'Resumable', 'data.smi', 8)['id']
    store.upload(identity, 'alice', 0, b'CCO\n')
    store.upload(identity, 'alice', 0, b'CCO\n')
    with pytest.raises(LibraryConflict):
        store.upload(identity, 'alice', 0, b'CCN\n')
    with pytest.raises(LibraryConflict):
        store.complete(identity, 'alice')
    with store.path(identity).open('ab') as stream:
        stream.write(b'partial-crashed-write')
    store.upload(identity, 'alice', 4, b'CCN\n')
    assert store.path(identity).read_bytes() == b'CCO\nCCN\n'
    store.complete(identity, 'alice')
    store.complete(identity, 'alice')
    assert store.drive_one() and not store.drive_one()
    assert store.get(identity, 'alice')['candidate_count'] == 2
    with pytest.raises(LibraryConflict):
        store.upload(identity, 'alice', 0, b'CCO\n')


def test_truncated_stored_source_is_never_published(service):
    store = service.libraries
    identity = upload(store)
    store.path(identity).write_bytes(b'CCO\n')
    store.drive_one()
    info = store.get(identity, 'alice')
    assert info['status'] == 'failed' and info['candidate_count'] == 0
    assert 'source size' in info['error']


def test_recovery_replays_gzip_without_duplicate_records(service, monkeypatch):
    store = service.libraries
    identity = upload(store, gzip.compress(b'CCO\n' * 600), 'data.smi.gz')
    commit = store._commit_records
    def interrupt(*args):
        commit(*args)
        raise RuntimeError('worker interrupted after commit')
    monkeypatch.setattr(store, '_commit_records', interrupt)
    store.drive_one()
    assert store.get(identity, 'alice')['processed'] == 250
    # Simulate process death: the next worker may reclaim the expired lease.
    with store.ledger.connect() as db:
        db.execute("UPDATE compound_libraries SET status='importing',lease_until=0 WHERE id=?", (identity,))
    resumed = LibraryStore(store.ledger, store.root)
    assert resumed.drive_one()
    info = resumed.get(identity, 'alice')
    assert info['status'] == 'ready' and info['processed'] == 600
    assert info['candidate_count'] == 1 and info['duplicate_count'] == 599


def test_cancel_fences_worker_and_prevents_publication(service, monkeypatch):
    store = service.libraries
    identity = upload(store, b'CCO\n' * 300)
    commit = store._commit_records
    def cancel(*args):
        store.control(identity, 'alice', 'cancel')
        commit(*args)
    monkeypatch.setattr(store, '_commit_records', cancel)
    store.drive_one()
    assert store.get(identity, 'alice')['status'] == 'cancelled'
    assert store.get(identity, 'alice')['processed'] == 0
    with pytest.raises(LibraryConflict):
        store.pool(identity, 'alice')


def test_large_source_requires_explicit_reproducible_pool(service, monkeypatch):
    identity = ready(service, b'CCO\nCCCO\nCCCCO\nCCCCCO\nCCCCCCO\n')
    store = service.libraries
    monkeypatch.setenv('SABLE_LIBRARY_MAX_POOL_SIZE', '3')
    with pytest.raises(ValueError, match='explicit sample'):
        service.create('alice', 'Optimize', identity)
    first = store.pool(identity, 'alice', 3, 21)
    second = store.pool(identity, 'alice', 3, 21)
    assert store.hydrate(first, 'alice')['candidates'] == store.hydrate(second, 'alice')['candidates']
    assert first['source_candidate_count'] == 5 and first['candidate_count'] == 3
    assert first['provenance']['selection'] == 'uniform_random_without_replacement'
    with pytest.raises(PermissionError):
        store.hydrate(first, 'bob')
    assert 'candidates' not in first


def test_import_limits_and_bad_column_mapping_are_reported(service, monkeypatch):
    store = service.libraries
    identity = upload(store, b'id,molecule\nA,CCO\n', 'bad.csv')
    store.drive_one()
    assert store.get(identity, 'alice')['status'] == 'failed'
    assert 'SMILES column' in store.get(identity, 'alice')['error']
    monkeypatch.setenv('SABLE_LIBRARY_MAX_EXPANDED_BYTES', '12')
    identity = upload(store, gzip.compress(b'CCO\n' * 1000), 'big.smi.gz')
    store.drive_one()
    assert store.get(identity, 'alice')['status'] == 'failed'
    assert 'Expanded file' in store.get(identity, 'alice')['error']


def test_file_larger_than_campaign_artifact_limit_and_custom_column_mapping(service):
    store = service.libraries
    # Real source properties put this above the old 3 MB text artifact limit.
    content = ('vendor,structure,description\n' + ''.join(f'Z{i},CCO,{"x" * 2100}\n' for i in range(1600))).encode()
    assert len(content) > 3_000_000
    identity = store.create('alice', 'Large CSV', 'large.csv', len(content),
                            {'smiles_column': 'structure', 'id_column': 'vendor'})['id']
    for offset in range(0, len(content), 1024 * 1024):
        store.upload(identity, 'alice', offset, content[offset:offset + 1024 * 1024])
    store.complete(identity, 'alice')
    store.drive_one()
    info = store.get(identity, 'alice')
    assert info['status'] == 'ready' and info['processed'] == 1600
    assert info['candidate_count'] == 1 and info['duplicate_count'] == 1599
    assert store.page(identity, 'alice', limit=1, records=True)['items'][0]['source_id'] == 'Z0'


def test_source_pagination_and_owner_isolation(service):
    store = service.libraries
    identity = ready(service)
    page = store.page(identity, 'alice', limit=2)
    assert len(page['items']) == 2 and page['next_cursor'] == 2
    assert len(store.page(identity, 'alice', after=2, limit=2)['items']) == 1
    assert store.list('bob')['items'] == []
    for operation in (lambda: store.get(identity, 'bob'), lambda: store.page(identity, 'bob'),
                      lambda: store.pool(identity, 'bob'), lambda: store.complete(identity, 'bob'),
                      lambda: store.control(identity, 'bob', 'cancel'),
                      lambda: service.create('bob', 'Optimize', identity)):
        with pytest.raises(PermissionError):
            operation()


def test_imported_library_runs_multiple_optimization_rounds_with_rdkit_only(service, monkeypatch):
    identity = ready(service)
    campaign = service.create('alice', 'Maximize QED on these compounds, two rounds of one', identity)
    grants = {(s.manifest.id, s.manifest.version, op.id) for s in service.registry._skills.values() for op in s.manifest.operations}
    executor = Executor(service.registry, service.ledger, grants={'alice': grants}, libraries=service.libraries)
    def choose(skill, worker, payload):
        assert set(payload['search_space'].values()) == {'CCO', 'CCN', 'CCCO'}
        measured = {row['Molecule_ID'] for row in payload['measurements']}
        return {'recommended_ids': [key for key in payload['search_space'] if key not in measured][:payload['batch_size']]}
    monkeypatch.setattr('sable_runtime.executor.run_worker', choose)
    def execute(skill_id, operation, action_id, inputs):
        skill = next(s for s in service.registry._skills.values() if s.manifest.id == skill_id)
        return executor.execute(Action(campaign_id=campaign['id'], action_id=action_id, skill_id=skill_id,
            skill_version=skill.manifest.version, skill_digest=skill.digest, operation_id=operation, inputs=inputs), owner='alice')
    refs, chosen = [], set()
    common = {'library_action_id': 'imported-library', 'targets': [{'name': 'qed', 'mode': 'MAX'}], 'strategy': 'single'}
    for index in range(2):
        batch = execute('baybe', 'recommend', f'batch-{index}', {**common, 'measurement_action_ids': refs, 'batch_size': 1, 'max_rounds': 2})
        assert batch['candidates'][0]['id'] not in chosen
        chosen.add(batch['candidates'][0]['id'])
        score = execute('rdkit-descriptors', 'calculate', f'score-{index}', {'source_action_id': f'batch-{index}', 'properties': ['qed']})
        assert score['observations'][0]['candidate_id'] in chosen
        refs.append(f'score-{index}')
    report = execute('baybe', 'rank', 'rank', {**common, 'measurement_action_ids': refs})
    assert report['library_size'] == 3 and report['evaluated_candidates'] == 2
    assert len(report['rankings']) == 2
    # Hydrated candidates are transient and never copied back to source action or campaign state.
    state = service.snapshot(campaign['id'], 'alice')
    assert 'candidates' not in state['results']['imported-library']
    assert 'healer' not in str(service.allowed) and 'boltz' not in str(service.allowed)


def test_actual_baybe_can_recommend_from_imported_pool(service):
    from sable_runtime.baybe_engine import recommend_molecules
    from rdkit.Chem import QED
    identity = ready(service)
    pool = service.libraries.hydrate(service.libraries.pool(identity, 'alice'), 'alice')
    candidates = {c['id']: c['smiles'] for c in pool['candidates']}
    selected = recommend_molecules(targets=[{'name': 'qed', 'mode': 'MAX'}], batch_size=1, encoding='ECFP', search_space=candidates)
    assert len(selected) == 1 and selected[0] in candidates
    measured = QED.qed(Chem.MolFromSmiles(candidates[selected[0]]))
    following = recommend_molecules(targets=[{'name': 'qed', 'mode': 'MAX'}], batch_size=1, encoding='ECFP',
        search_space=candidates, measurement_data=[{'Molecule_ID': selected[0], 'qed': measured}])
    assert len(following) == 1 and following[0] in candidates and following[0] != selected[0]


def test_api_upload_import_reuse_and_cross_owner_access(service):
    def user(authorization: str | None = Header(default=None)):
        if authorization not in {'Bearer alice', 'Bearer bob'}:
            raise HTTPException(401, 'Authentication required')
        return SimpleNamespace(id=authorization.split()[1])
    app = FastAPI()
    app.include_router(make_router(user, lambda: service))
    app.include_router(campaign_router(user, lambda: service))
    with TestClient(app) as client:
        alice, bob = {'Authorization': 'Bearer alice'}, {'Authorization': 'Bearer bob'}
        assert client.get('/v2/libraries').status_code == 401
        assert client.get('/v2/libraries/settings', headers=alice).status_code == 200
        response = client.post('/v2/libraries', headers=alice, json={'name': 'Catalog', 'filename': 'catalog.smi', 'size_bytes': 8})
        assert response.status_code == 201
        identity = response.json()['id']
        path = '/v2/libraries/' + identity
        assert client.put(path + '/content?offset=0', headers=bob, content=b'CCO\n').status_code == 404
        assert client.put(path + '/content?offset=4', headers=alice, content=b'CCO\n').status_code == 409
        assert client.put(path + '/content?offset=0', headers=alice, content=b'CCO\nCCN\n').status_code == 200
        assert client.post(path + '/complete', headers=alice).status_code == 202
        service.libraries.drive_one()
        assert client.get(path, headers=alice).json()['status'] == 'ready'
        assert client.get(path + '/records', headers=alice).json()['total_count'] == 2
        assert client.get(path + '/compounds', headers=bob).status_code == 404
        response = client.post('/v2/campaigns', headers=alice, json={'message': 'Maximize QED', 'library_id': identity})
        assert response.status_code == 200 and 'imported-library' in response.json()['results']
        assert client.post('/v2/campaigns', headers=bob, json={'message': 'Optimize', 'library_id': identity}).status_code == 404
