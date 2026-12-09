"""Excel imports retain chemical/vendor identity and usable row provenance."""
from datetime import date
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZIP_DEFLATED, ZipFile

from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook
import pytest

from server.routers.libraries import make_router
from test_compound_libraries import service


def workbook_bytes(rows, *, second=None):
    book = Workbook()
    book.active.title = 'Compounds'
    for row in rows:
        book.active.append(row)
    if second is not None:
        sheet = book.create_sheet('Selected compounds')
        for row in second:
            sheet.append(row)
    stream = BytesIO()
    book.save(stream)
    book.close()
    return stream.getvalue()


def imported(service, content, *, filename='vendor.xlsx', options=None):
    store = service.libraries
    identity = store.create('alice', 'Spreadsheet library', filename, len(content), options)['id']
    store.upload(identity, 'alice', 0, content)
    store.complete(identity, 'alice')
    store.drive_one()
    return identity, store.get(identity, 'alice')


def test_xlsx_preserves_ids_types_row_locations_and_duplicates(service):
    book = Workbook()
    book.active.title = 'Enamine export'
    for row in [[], ['SMILES', 'Enamine_ID', 'Price', 'Received', 'Available'],
                ['CCO', '000123', 4.5, date(2026, 12, 9), True], [],
                ['OCC', 124, 5], ['CCN', 'A-2'], ['invalid', 'BAD'], [None, 'MISSING']]:
        book.active.append(row)
    book.active['B5'].number_format = '000000'
    output = BytesIO(); book.save(output); book.close()
    identity, info = imported(service, output.getvalue())
    assert info['status'] == 'ready', info['error']
    assert (info['processed'], info['candidate_count'], info['duplicate_count'], info['invalid_count']) == (5, 2, 1, 2)
    rows = service.libraries.page(identity, 'alice', records=True)['items']
    assert [row['source_id'] for row in rows] == ['000123', '000124', 'A-2', 'BAD', 'MISSING']
    assert rows[0]['properties']['Price'] == '4.5'
    assert rows[0]['properties']['Available'] == 'True'
    assert rows[0]['properties']['Received'].startswith('2026-12-09')
    assert [row['properties']['__sable_excel__']['row'] for row in rows] == [3, 5, 6, 7, 8]
    assert rows[0]['properties']['__sable_excel__']['worksheet'] == 'Enamine export'
    assert rows[-1]['error'] == 'missing_smiles'
    campaign = service.create('alice', 'Maximize QED using this library', identity)
    pool = service.libraries.hydrate(campaign['results']['imported-library'], 'alice')
    assert {candidate['smiles'] for candidate in pool['candidates']} == {'CCO', 'CCN'}


def test_xlsx_selected_worksheet_and_columns_pass_through_api(service):
    content = workbook_bytes([['Read me'], ['Use the second worksheet']], second=[['Structure', 'Catalog'], ['CCO', 'ENA-1']])
    app = FastAPI()
    app.include_router(make_router(lambda: SimpleNamespace(id='alice'), lambda: service))
    with TestClient(app) as client:
        response = client.post('/v2/libraries', json={'name': 'Excel export', 'filename': 'export.XLSX', 'size_bytes': len(content),
            'worksheet': 'Selected compounds', 'smiles_column': 'Structure', 'id_column': 'Catalog'})
        assert response.status_code == 201
        identity = response.json()['id']
        assert client.put(f'/v2/libraries/{identity}/content?offset=0', content=content).status_code == 200
        assert client.post(f'/v2/libraries/{identity}/complete').status_code == 202
        service.libraries.drive_one()
        assert client.get(f'/v2/libraries/{identity}').json()['status'] == 'ready'
        rows = client.get(f'/v2/libraries/{identity}/records').json()['items']
        assert len(rows) == 1 and rows[0]['source_id'] == 'ENA-1'
        assert rows[0]['properties']['__sable_excel__']['worksheet'] == 'Selected compounds'
        campaign = service.create('alice', 'Optimize QED', identity)
        assert campaign['results']['imported-library']['provenance']['import_options'] == {
            'worksheet': 'Selected compounds', 'smiles_column': 'Structure', 'id_column': 'Catalog'}


def test_xlsx_formulas_and_error_cells_are_not_used_as_identity(service):
    data = workbook_bytes([['SMILES', 'ID', 'Price'], ['CCO', 'valid', '=2+2'],
                           ['="CCN"', 'formula-structure'], ['CCN', '=1+1'], ['#N/A', 'bad-cell']])
    identity, info = imported(service, data)
    assert info['status'] == 'ready'
    assert info['candidate_count'] == 1 and info['invalid_count'] == 3
    rows = service.libraries.page(identity, 'alice', records=True)['items']
    assert rows[0]['properties']['Price'] == '=2+2'
    assert [row['error'] for row in rows] == [None, 'excel_formula_in_smiles_or_id', 'excel_formula_in_smiles_or_id', 'excel_cell_error']


@pytest.mark.parametrize('options,rows,message', [
    ({'worksheet': 'Missing'}, [['SMILES'], ['CCO']], 'existing Excel worksheet'),
    ({'smiles_column': 'Structure'}, [['SMILES'], ['CCO']], 'SMILES column'),
    ({'id_column': 'Catalog'}, [['SMILES'], ['CCO']], 'ID column'),
    ({}, [['SMILES', 'ID', 'ID'], ['CCO', 'one', 'two']], 'unique'),
    ({}, [['SMILES', '__sable_excel__'], ['CCO', 'custom']], '__sable_excel__'),
    ({}, [], 'empty'),
])
def test_bad_worksheet_or_headers_do_not_publish_a_library(service, options, rows, message):
    _, info = imported(service, workbook_bytes(rows), options=options)
    assert info['status'] == 'failed' and info['candidate_count'] == 0
    assert message in info['error']


def test_xlsx_ignores_incorrect_worksheet_dimensions(service):
    original = workbook_bytes([['SMILES', 'ID'], ['CCO', 'a'], ['CCN', 'b']])
    output = BytesIO()
    with ZipFile(BytesIO(original)) as before, ZipFile(output, 'w', ZIP_DEFLATED) as after:
        for entry in before.infolist():
            data = before.read(entry.filename)
            if entry.filename == 'xl/worksheets/sheet1.xml':
                data = data.replace(b'ref="A1:B3"', b'ref="A1:A1"')
            after.writestr(entry.filename, data)
    _, info = imported(service, output.getvalue())
    assert info['status'] == 'ready' and info['candidate_count'] == 2


def test_excel_file_and_expanded_workbook_allowances(service, monkeypatch):
    monkeypatch.setenv('SABLE_LIBRARY_MAX_EXCEL_BYTES', '10')
    with pytest.raises(ValueError, match='Excel workbook'):
        service.libraries.create('alice', 'Oversized', 'library.xlsx', 11)
    monkeypatch.setenv('SABLE_LIBRARY_MAX_EXCEL_BYTES', '67108864')
    monkeypatch.setenv('SABLE_LIBRARY_MAX_EXCEL_EXPANDED_BYTES', '10')
    _, info = imported(service, workbook_bytes([['SMILES'], ['CCO']]))
    assert info['status'] == 'failed' and 'Expanded Excel workbook' in info['error']


def test_corrupt_workbook_fails_and_gzip_excel_is_rejected(service):
    _, info = imported(service, b'not an Excel workbook')
    assert info['status'] == 'failed' and 'Invalid or encrypted XLSX' in info['error']
    with pytest.raises(ValueError, match='text formats'):
        service.libraries.create('alice', 'Unsupported', 'library.xlsx.gz', 10)


@pytest.mark.parametrize('options,expected_smiles', [({}, {'CCO'}),
    ({'worksheet': 'Custom', 'smiles_column': 'Compound', 'id_column': 'Catalog'}, {'C[C@H](O)F', 'C[C@@H](O)F'})])
def test_legacy_xls_with_formatted_ids_and_worksheet_selection(service, options, expected_smiles):
    # Fixture is generated by fixtures/make_excel_library.py with xlwt==1.3.0.
    content = (Path(__file__).parent / 'fixtures/library.xls').read_bytes()
    identity, info = imported(service, content, filename='legacy.xls', options=options)
    assert info['status'] == 'ready', info['error']
    candidates = service.libraries.page(identity, 'alice')['items']
    assert {candidate['smiles'] for candidate in candidates} == expected_smiles
    rows = service.libraries.page(identity, 'alice', records=True)['items']
    assert rows[0]['properties']['__sable_excel__']['reader'] == 'xlrd'
    if not options:
        assert [row['source_id'] for row in rows] == ['000123', '000124', 'BAD']
        assert rows[0]['properties']['Received'].startswith('2026-12-09')
        assert info['duplicate_count'] == 1 and info['invalid_count'] == 1


def test_excel_import_resumes_at_record_checkpoint(service, monkeypatch):
    data = workbook_bytes([['SMILES', 'ID'], *[['CCO', f'Z{number}'] for number in range(600)]])
    store = service.libraries
    commit = store._commit_records
    def fail_after_commit(*args):
        commit(*args)
        raise RuntimeError('simulated worker interruption')
    monkeypatch.setattr(store, '_commit_records', fail_after_commit)
    identity, info = imported(service, data)
    assert info['status'] == 'failed' and info['processed'] == 250
    monkeypatch.setattr(store, '_commit_records', commit)
    store.control(identity, 'alice', 'retry')
    store.drive_one()
    info = store.get(identity, 'alice')
    assert info['status'] == 'ready' and info['processed'] == 600 and info['duplicate_count'] == 599
    rows = store.page(identity, 'alice', after=598, records=True)['items']
    assert rows[-1]['source_id'] == 'Z599'
    assert rows[-1]['properties']['__sable_excel__']['row'] == 601
