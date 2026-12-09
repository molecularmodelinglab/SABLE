"""Streaming chemical records and bounded Excel worksheet imports."""
import csv
import gzip
import io
import json
from pathlib import Path


class BoundedReader(io.RawIOBase):
    def __init__(self, source, maximum):
        self.source, self.maximum, self.count = source, maximum, 0

    def readable(self):
        return True

    def readinto(self, buffer):
        data = self.source.read(len(buffer))
        self.count += len(data)
        if self.count > self.maximum:
            raise ValueError('Expanded file exceeds the library import allowance')
        buffer[:len(data)] = data
        return len(data)


def records(path, filename, options, max_bytes):
    """Yield (source ID, SMILES, properties, error) including malformed records.

    SDF record boundaries are read explicitly so one corrupt record does not
    consume its successor. A record has a separate 2 MB limit. Gzip recovery
    replays the stream and skips already committed records in the importer.
    """
    from rdkit import Chem, rdBase
    name = filename.lower()
    if name.endswith(('.xlsx', '.xls')):
        from .excel_import import excel_records
        yield from excel_records(path, filename, options, max_bytes)
        return
    opener = gzip.open if name.endswith('.gz') else open
    suffix = Path(name.removesuffix('.gz')).suffix
    with opener(path, 'rb') as raw:
        stream = io.TextIOWrapper(io.BufferedReader(BoundedReader(raw, max_bytes)),
                                  encoding='utf-8-sig', errors='strict', newline='')
        if suffix == '.sdf':
            block, size, oversized = [], 0, False
            for line in limited_lines(stream):
                size += len(line.encode('utf-8'))
                oversized = oversized or size > 2_000_000
                if not oversized:
                    block.append(line)
                if line.strip() != '$$$$':
                    continue
                if oversized:
                    yield '', '', {}, 'record_too_large'
                else:
                    text = ''.join(block)
                    with rdBase.BlockLogs():
                        supplier = Chem.ForwardSDMolSupplier(io.BytesIO(text.encode()), removeHs=True)
                        mol = next(supplier, None)
                    if mol is None:
                        yield '', '', {}, 'invalid_sdf_record'
                    else:
                        props = {key: mol.GetProp(key) for key in mol.GetPropNames(includePrivate=False, includeComputed=False)}
                        title = mol.GetProp('_Name') if mol.HasProp('_Name') else ''
                        identity = props.get(options.get('id_column', ''), title)
                        yield identity, Chem.MolToSmiles(mol, isomericSmiles=True), props, None
                block, size, oversized = [], 0, False
            if oversized or any(line.strip() for line in block):
                # Missing delimiters are reported instead of silently dropping a molecule.
                yield '', '', {}, 'unterminated_sdf_record'
        elif suffix == '.csv':
            lines = CSVLines(stream)
            reader = csv.DictReader(lines)
            smiles_column = options.get('smiles_column') or next(
                (field for field in (reader.fieldnames or []) if field.lower() == 'smiles'), None)
            if not smiles_column or smiles_column not in (reader.fieldnames or []):
                raise ValueError('Select an existing SMILES column for the CSV file')
            id_column = options.get('id_column') or next(
                (field for field in (reader.fieldnames or []) if field.lower() in {'id', 'compound_id', 'catalog_id', 'enamine_id'}), None)
            if options.get('id_column') and id_column not in reader.fieldnames:
                raise ValueError('The selected ID column is missing from the CSV file')
            lines.size = 0
            for row in reader:
                lines.size = 0
                if None in row or any(value is None for value in row.values()):
                    yield '', '', {}, 'invalid_csv_row'
                    continue
                if len(json.dumps(row)) > 2_000_000:
                    yield '', '', {}, 'record_too_large'
                    continue
                yield row.get(id_column, '') if id_column else '', row[smiles_column].strip(), row, None
        else:
            for line in limited_lines(stream):
                line = line.strip()
                if not line or line.startswith('#'):
                    continue
                fields = line.split(maxsplit=1)
                yield fields[1] if len(fields) > 1 else '', fields[0], {}, None


class CSVLines:
    """Bound an entire CSV record, including quoted multiline fields."""
    def __init__(self, stream):
        self.lines = iter(limited_lines(stream))
        self.size = 0

    def __iter__(self):
        return self

    def __next__(self):
        line = next(self.lines)
        self.size += len(line.encode('utf-8'))
        if self.size > 2_000_000:
            raise ValueError('A CSV record exceeds the 2 MB record limit')
        return line


def limited_lines(stream):
    while True:
        line = stream.readline(2_000_001)
        if not line:
            return
        if len(line) > 2_000_000:
            raise ValueError('A source line exceeds the 2 MB record limit')
        yield line
