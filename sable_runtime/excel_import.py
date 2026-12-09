"""Excel tables as molecular records; workbook code is never executed."""
from dataclasses import dataclass
from datetime import date, datetime, time
import json
import math
from pathlib import Path
import re
from zipfile import BadZipFile, ZipFile


SOURCE_KEY = '__sable_excel__'


@dataclass(frozen=True)
class Cell:
    value: object = None
    kind: str = 'value'
    number_format: str = ''


def cell_text(cell):
    value = cell.value
    if value is None:
        return ''
    if cell.kind == 'formula':
        return value if isinstance(value, str) else (getattr(value, 'text', None) or '=formula')
    if isinstance(value, (date, datetime, time)):
        return value.isoformat()
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (float, int)):
        if not math.isfinite(value):
            return str(value)
        if int(value) == value:
            # Common vendor exports store numeric IDs with an all-zero display format.
            if re.fullmatch(r'0{2,64}', cell.number_format):
                return f'{int(value):0{len(cell.number_format)}d}'
            return str(int(value))
    return str(value)


def blank(cell):
    return cell.value is None or (isinstance(cell.value, str) and not cell.value.strip())


def table_records(rows, worksheet, options, reader, version):
    headers = None
    smiles_index = id_index = None
    for row_number, cells in rows:
        cells = list(cells)
        while cells and blank(cells[-1]):
            cells.pop()
        if not cells:
            continue
        if headers is None:
            if len(cells) > 1024:
                raise ValueError('Excel tables support at most 1024 named columns')
            if any(cell.kind != 'value' for cell in cells):
                raise ValueError('Excel column headers must be saved values, not formulas or errors')
            headers = [cell_text(cell).strip() for cell in cells]
            if not all(headers) or len(set(headers)) != len(headers) or SOURCE_KEY in headers:
                raise ValueError(f'Excel column headers must be nonempty, unique, and must not use {SOURCE_KEY}')
            smiles_column = options.get('smiles_column') or next((key for key in headers if key.lower() == 'smiles'), None)
            if not smiles_column or smiles_column not in headers:
                raise ValueError('Select an existing SMILES column for the Excel worksheet')
            id_column = options.get('id_column') or next(
                (key for key in headers if key.lower() in {'id', 'compound_id', 'catalog_id', 'enamine_id'}), None)
            if id_column and id_column not in headers:
                raise ValueError('The selected ID column is missing from the Excel worksheet')
            smiles_index = headers.index(smiles_column)
            id_index = headers.index(id_column) if id_column else None
            continue
        source = {SOURCE_KEY: {'worksheet': worksheet, 'row': row_number, 'reader': reader, 'version': version}}
        if len(cells) > len(headers):
            yield '', '', source, 'excel_cells_without_headers'
            continue
        cells.extend(Cell() for _ in range(len(headers) - len(cells)))
        properties = {key: cell_text(cell) for key, cell in zip(headers, cells)}
        properties.update(source)
        identity = cell_text(cells[id_index]) if id_index is not None else ''
        smiles = cell_text(cells[smiles_index]).strip()
        critical = [cells[smiles_index]] + ([cells[id_index]] if id_index is not None else [])
        error = None
        if any(cell.kind == 'formula' for cell in critical):
            error = 'excel_formula_in_smiles_or_id'
        elif any(cell.kind == 'error' for cell in critical):
            error = 'excel_cell_error'
        elif not smiles:
            error = 'missing_smiles'
        if len(json.dumps(properties).encode('utf-8')) > 2_000_000:
            yield '', '', source, 'record_too_large'
        else:
            yield identity, smiles, properties, error
    if headers is None:
        raise ValueError('The selected Excel worksheet is empty')


def excel_records(path, filename, options, max_bytes):
    from .libraries import settings
    limits = settings()
    if Path(path).stat().st_size > min(limits['max_excel_bytes'], max_bytes):
        raise ValueError('Excel workbook exceeds the configured file allowance')
    if filename.lower().endswith('.xlsx'):
        yield from xlsx_records(path, options, min(max_bytes, limits['max_excel_expanded_bytes']))
    else:
        yield from xls_records(path, options)


def xlsx_records(path, options, max_bytes):
    import openpyxl
    try:
        with ZipFile(path) as archive:
            entries = archive.infolist()
            if sum(entry.file_size for entry in entries) > max_bytes:
                raise ValueError('Expanded Excel workbook exceeds the configured allowance')
            if any(entry.flag_bits & 1 for entry in entries):
                raise ValueError('Password-protected Excel workbooks must be saved without encryption')
            if len({entry.filename for entry in entries}) != len(entries):
                raise ValueError('Excel workbook contains duplicate archive entries')
    except BadZipFile:
        raise ValueError('Invalid or encrypted XLSX workbook; save it as an unencrypted Excel file') from None
    # Open as a stream because the raw-source store deliberately uses a .source suffix.
    with Path(path).open('rb') as source:
        workbook = openpyxl.load_workbook(source, read_only=True, data_only=False, keep_links=False)
        try:
            available = {sheet.title: sheet for sheet in workbook.worksheets}
            name = options.get('worksheet') or next(iter(available), None)
            if name not in available:
                raise ValueError('Select an existing Excel worksheet; available sheets: ' + ', '.join(available))
            sheet = available[name]
            # Spreadsheet exporters sometimes write incorrect used-range metadata.
            sheet.reset_dimensions()
            rows = ((number, [Cell(cell.value, {'f': 'formula', 'e': 'error'}.get(cell.data_type, 'value'), cell.number_format)
                              for cell in cells]) for number, cells in enumerate(sheet.iter_rows(), 1))
            yield from table_records(rows, name, options, 'openpyxl', openpyxl.__version__)
        finally:
            workbook.close()


def xls_records(path, options):
    import xlrd
    workbook = xlrd.open_workbook(filename=str(path), on_demand=True, formatting_info=True)
    try:
        names = workbook.sheet_names()
        name = options.get('worksheet') or (names[0] if names else None)
        if name not in names:
            raise ValueError('Select an existing Excel worksheet; available sheets: ' + ', '.join(names))
        sheet = workbook.sheet_by_name(name)

        def rows():
            for number in range(sheet.nrows):
                cells = []
                for column, cell in enumerate(sheet.row(number)):
                    value, kind = cell.value, 'value'
                    if cell.ctype == xlrd.XL_CELL_DATE:
                        value = xlrd.xldate_as_datetime(value, workbook.datemode)
                    elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                        value = bool(value)
                    elif cell.ctype == xlrd.XL_CELL_ERROR:
                        value, kind = xlrd.error_text_from_code.get(value, '#ERROR'), 'error'
                    style = workbook.xf_list[sheet.cell_xf_index(number, column)]
                    number_format = workbook.format_map[style.format_key].format_str
                    cells.append(Cell(value, kind, number_format))
                yield number + 1, cells

        yield from table_records(rows(), name, options, 'xlrd', xlrd.__version__)
    finally:
        workbook.release_resources()
