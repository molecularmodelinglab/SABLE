"""Reusable compound libraries, resumable uploads and durable streaming imports."""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import random
import re
import time
from uuid import uuid4


class LibraryConflict(ValueError):
    pass


# SQLite test schema; the PostgreSQL migration freezes the corresponding DDL.
TABLES = (
    '''CREATE TABLE compound_libraries (
        id TEXT PRIMARY KEY, owner OWNER_TYPE NOT NULL, name TEXT NOT NULL,
        filename TEXT NOT NULL, size_bytes BIGINT NOT NULL, uploaded_bytes BIGINT NOT NULL DEFAULT 0,
        status TEXT NOT NULL, options TEXT NOT NULL, sha256 TEXT, rdkit_version TEXT,
        processed BIGINT NOT NULL DEFAULT 0, candidate_count BIGINT NOT NULL DEFAULT 0,
        invalid_count BIGINT NOT NULL DEFAULT 0, duplicate_count BIGINT NOT NULL DEFAULT 0,
        error TEXT, token TEXT, lease_until DOUBLE PRECISION NOT NULL DEFAULT 0,
        created DOUBLE PRECISION NOT NULL)''',
    'CREATE INDEX compound_library_owner ON compound_libraries(owner,created,id)',
    'CREATE INDEX compound_library_queue ON compound_libraries(status,lease_until,created)',
    '''CREATE TABLE library_candidates (
        library_id TEXT NOT NULL REFERENCES compound_libraries(id) ON DELETE CASCADE,
        ordinal BIGINT NOT NULL, id TEXT NOT NULL, smiles TEXT NOT NULL,
        PRIMARY KEY(library_id,id), UNIQUE(library_id,ordinal))''',
    '''CREATE TABLE library_records (
        library_id TEXT NOT NULL REFERENCES compound_libraries(id) ON DELETE CASCADE,
        record_number BIGINT NOT NULL, source_id TEXT NOT NULL, input_smiles TEXT NOT NULL,
        properties TEXT NOT NULL, candidate_id TEXT, error TEXT,
        PRIMARY KEY(library_id,record_number))''',
    '''CREATE TABLE library_pools (
        id TEXT PRIMARY KEY, library_id TEXT NOT NULL REFERENCES compound_libraries(id),
        owner OWNER_TYPE NOT NULL, method TEXT NOT NULL, seed INTEGER NOT NULL,
        candidate_count INTEGER NOT NULL, ordinals TEXT NOT NULL)''',
)


def settings():
    return {
        'max_upload_bytes': int(os.getenv('SABLE_LIBRARY_MAX_UPLOAD_BYTES', '5000000000')),
        'max_expanded_bytes': int(os.getenv('SABLE_LIBRARY_MAX_EXPANDED_BYTES', '50000000000')),
        'max_records': int(os.getenv('SABLE_LIBRARY_MAX_RECORDS', '10000000')),
        'max_pool_size': int(os.getenv('SABLE_LIBRARY_MAX_POOL_SIZE', '5000')),
        'max_excel_bytes': int(os.getenv('SABLE_LIBRARY_MAX_EXCEL_BYTES', '67108864')),
        'max_excel_expanded_bytes': int(os.getenv('SABLE_LIBRARY_MAX_EXCEL_EXPANDED_BYTES', '268435456')),
        'chunk_bytes': 4 * 1024 * 1024,
    }


class LibraryStore:
    def __init__(self, ledger, root=None):
        self.ledger = ledger
        self.root = Path(root or os.getenv('SABLE_LIBRARY_DIR', 'data/libraries')).resolve()
        if not ledger.postgres:
            with ledger.connect() as db:
                for sql in TABLES:
                    db.execute(sql.replace('CREATE TABLE ', 'CREATE TABLE IF NOT EXISTS ')
                               .replace('CREATE INDEX ', 'CREATE INDEX IF NOT EXISTS ')
                               .replace('OWNER_TYPE', 'TEXT'))

    @contextmanager
    def locked(self, identity, owner):
        with self.ledger.connect() as db:
            db.begin_write()
            yield db, self.owned(db, identity, owner, lock=True)

    def owned(self, db, identity, owner, lock=False):
        suffix = ' FOR UPDATE' if lock and self.ledger.postgres else ''
        row = db.execute('SELECT * FROM compound_libraries WHERE id=? AND owner=?' + suffix,
                         (identity, owner)).fetchone()
        if row is None:
            raise PermissionError('Library is not available')
        return dict(row)

    @staticmethod
    def public(row):
        return {key: value for key, value in dict(row).items() if key not in {'owner', 'token', 'lease_until', 'options'}}

    def path(self, identity):
        if not re.fullmatch(r'library-[a-f0-9]{32}', identity):
            raise ValueError('Invalid library ID')
        return self.root / (identity + '.source')

    def create(self, owner, name, filename, size_bytes, options=None):
        options = dict(options or {})
        if not name.strip() or len(name) > 200 or not filename or len(filename) > 200:
            raise ValueError('A library name and filename are required (maximum 200 characters)')
        excel = filename.lower().endswith(('.xlsx', '.xls'))
        if not excel and not filename.lower().removesuffix('.gz').endswith(('.sdf', '.csv', '.smi', '.smiles', '.txt')):
            raise ValueError('Use Excel (.xlsx/.xls), SDF, CSV, SMILES or TXT; text formats also support gzip')
        if type(size_bytes) is not int or not 0 < size_bytes <= settings()['max_upload_bytes']:
            raise ValueError('File exceeds the configured upload allowance or is empty')
        if excel and size_bytes > settings()['max_excel_bytes']:
            raise ValueError('Excel workbook exceeds the configured file allowance')
        if set(options) - {'smiles_column', 'id_column', 'worksheet'} or any(not isinstance(v, str) or len(v) > 200 for v in options.values()):
            raise ValueError('Invalid source column mapping')
        identity = 'library-' + uuid4().hex
        self.root.mkdir(parents=True, exist_ok=True)
        with self.ledger.connect() as db:
            db.begin_write()
            db.execute('''INSERT INTO compound_libraries
                (id,owner,name,filename,size_bytes,status,options,created) VALUES(?,?,?,?,?,?,?,?)''',
                (identity, owner, name.strip(), filename, size_bytes, 'uploading', json.dumps(options), time.time()))
        return self.get(identity, owner)

    def get(self, identity, owner):
        with self.ledger.connect() as db:
            return self.public(self.owned(db, identity, owner))

    def list(self, owner, before=None, limit=25):
        if not 1 <= limit <= 100:
            raise ValueError('Invalid page size')
        with self.ledger.connect() as db:
            cursor, params = '', [owner]
            if before:
                record = self.owned(db, before, owner)
                cursor = ' AND (created < ? OR (created = ? AND id < ?))'
                params.extend([record['created'], record['created'], before])
            rows = db.execute('SELECT * FROM compound_libraries WHERE owner=?' + cursor +
                              ' ORDER BY created DESC,id DESC LIMIT ?', [*params, limit + 1]).fetchall()
        return {'items': [self.public(r) for r in rows[:limit]],
                'next_cursor': rows[limit - 1]['id'] if len(rows) > limit else None}

    def upload(self, identity, owner, offset, data):
        if not data or len(data) > settings()['chunk_bytes'] or offset < 0:
            raise ValueError('Invalid upload chunk')
        with self.locked(identity, owner) as (db, row):
            if row['status'] != 'uploading':
                raise LibraryConflict('Library is no longer accepting file data')
            path = self.path(identity)
            if offset < row['uploaded_bytes'] and offset + len(data) <= row['uploaded_bytes']:
                with path.open('rb') as stream:
                    stream.seek(offset)
                    if stream.read(len(data)) != data:
                        raise LibraryConflict('Retried chunk differs from the uploaded file')
                return self.public(row)
            if offset != row['uploaded_bytes'] or offset + len(data) > row['size_bytes']:
                raise LibraryConflict('Upload offset or file size differs; resume from uploaded_bytes')
            new_file = not path.exists()
            with path.open('w+b' if new_file else 'r+b') as stream:
                if new_file:
                    os.chmod(path, 0o600)
                stream.truncate(offset)  # Recover an interrupted write whose DB update rolled back.
                stream.seek(offset)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            if new_file:
                directory = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)
            db.execute('UPDATE compound_libraries SET uploaded_bytes=? WHERE id=?', (offset + len(data), identity))
            row['uploaded_bytes'] = offset + len(data)
            return self.public(row)

    def complete(self, identity, owner):
        with self.locked(identity, owner) as (db, row):
            if row['status'] == 'uploading':
                if row['uploaded_bytes'] != row['size_bytes']:
                    raise LibraryConflict('Finish uploading the file before importing it')
                db.execute("UPDATE compound_libraries SET status='queued' WHERE id=?", (identity,))
            elif row['status'] not in {'queued', 'importing', 'ready'}:
                raise LibraryConflict('Import is not ready to start')
        return self.get(identity, owner)

    def control(self, identity, owner, operation):
        with self.locked(identity, owner) as (db, row):
            if operation == 'cancel' and row['status'] in {'uploading', 'queued', 'importing', 'failed'}:
                db.execute("UPDATE compound_libraries SET status='cancelled',token=NULL,lease_until=0 WHERE id=?", (identity,))
            elif operation == 'retry' and row['status'] == 'failed':
                db.execute("UPDATE compound_libraries SET status='queued',error=NULL,token=NULL,lease_until=0 WHERE id=?", (identity,))
            else:
                raise LibraryConflict('This import cannot perform that operation')
        return self.get(identity, owner)

    def page(self, identity, owner, after=0, limit=50, records=False):
        if after < 0 or not 1 <= limit <= 100:
            raise ValueError('Invalid library page')
        with self.ledger.connect() as db:
            row = self.owned(db, identity, owner)
            table, column = ('library_records', 'record_number') if records else ('library_candidates', 'ordinal')
            rows = db.execute(f'SELECT * FROM {table} WHERE library_id=? AND {column}>? ORDER BY {column} LIMIT ?',
                              (identity, after, limit + 1)).fetchall()
            items = [dict(r) for r in rows[:limit]]
            for item in items:
                if 'properties' in item:
                    item['properties'] = json.loads(item['properties'])
        return {'items': items, 'next_cursor': items[-1][column] if len(rows) > limit else None,
                'total_count': row['processed'] if records else row['candidate_count']}

    def pool(self, identity, owner, sample_size=None, seed=42):
        """Freeze a bounded selection without loading the full library into RAM."""
        with self.ledger.connect() as db:
            row = self.owned(db, identity, owner)
            if row['status'] != 'ready':
                raise LibraryConflict('Wait for the library import to finish')
            total = row['candidate_count']
            size = total if sample_size is None else sample_size
            if type(size) is not int or not 1 <= size <= min(total, settings()['max_pool_size']):
                raise ValueError(f'Select a search space of 1 to {min(total, settings()["max_pool_size"])} compounds; larger libraries require an explicit sample size')
            if type(seed) is not int or not 0 <= seed <= 2147483647:
                raise ValueError('Invalid sampling seed')
            ordinals = sorted(random.Random(seed).sample(range(1, total + 1), size)) if size < total else []
            pool_id = 'pool-' + uuid4().hex
            method = 'uniform_random_without_replacement' if size < total else 'all'
            db.execute('INSERT INTO library_pools(id,library_id,owner,method,seed,candidate_count,ordinals) VALUES(?,?,?,?,?,?,?)',
                       (pool_id, identity, owner, method, seed, size, json.dumps(ordinals)))
        return {'kind': 'candidate_library', 'library_id': identity, 'pool_id': pool_id,
                'name': row['name'], 'candidate_count': size, 'source_candidate_count': total,
                'constraints': {'scaffold_smarts': None, 'property_filters': []},
                'provenance': {'source': 'imported_library', 'filename': row['filename'], 'sha256': row['sha256'],
                               'rdkit_version': row['rdkit_version'], 'import_options': json.loads(row['options']),
                               'selection': method, 'seed': seed}}

    def hydrate(self, result, owner):
        if result.get('kind') != 'candidate_library' or not result.get('pool_id'):
            return result
        with self.ledger.connect() as db:
            pool = db.execute('SELECT * FROM library_pools WHERE id=? AND owner=?', (result['pool_id'], owner)).fetchone()
            if pool is None or pool['library_id'] != result.get('library_id'):
                raise PermissionError('Library selection is not available')
            self.owned(db, pool['library_id'], owner)
            # Existing campaigns keep their bounded selection even if the deployment cap changes.
            ordinals = json.loads(pool['ordinals'])
            candidates = []
            if ordinals:
                for offset in range(0, len(ordinals), 500):
                    chunk = ordinals[offset:offset + 500]
                    candidates.extend(dict(r) for r in db.execute(
                        'SELECT id,smiles FROM library_candidates WHERE library_id=? AND ordinal IN (' + ','.join('?' for _ in chunk) + ') ORDER BY ordinal',
                        [pool['library_id'], *chunk]).fetchall())
            else:
                candidates = [dict(r) for r in db.execute('SELECT id,smiles FROM library_candidates WHERE library_id=? ORDER BY ordinal LIMIT ?',
                              (pool['library_id'], pool['candidate_count'])).fetchall()]
            if len(candidates) != pool['candidate_count']:
                raise LibraryConflict('The pinned search space is incomplete')
        return {**result, 'candidates': candidates}

    def drive_one(self):
        """Claim an import independently of campaign model and oracle workers."""
        with self.ledger.connect() as db:
            db.begin_write()
            suffix = ' FOR UPDATE SKIP LOCKED' if self.ledger.postgres else ''
            row = db.execute("SELECT * FROM compound_libraries WHERE status='queued' OR (status='importing' AND lease_until<?) ORDER BY created LIMIT 1" + suffix,
                             (time.time(),)).fetchone()
            if row is None:
                return False
            row, token = dict(row), uuid4().hex
            db.execute("UPDATE compound_libraries SET status='importing',token=?,lease_until=? WHERE id=?",
                       (token, time.time() + 120, row['id']))
        try:
            self._import(row, token)
        except Exception as exc:
            with self.ledger.connect() as db:
                db.execute("UPDATE compound_libraries SET status='failed',error=?,token=NULL,lease_until=0 WHERE id=? AND token=?",
                           (str(exc)[:1000], row['id'], token))
        return True

    def _heartbeat(self, identity, token):
        with self.ledger.connect() as db:
            changed = db.execute("UPDATE compound_libraries SET lease_until=? WHERE id=? AND token=? AND status='importing'",
                                 (time.time() + 120, identity, token))
            if changed.rowcount != 1:
                raise LibraryConflict('Import cancelled or worker lease superseded')

    def _import(self, row, token):
        from rdkit import rdBase
        from .library_import import records
        from .science import canonical
        identity, digest = row['id'], sha256()
        if self.path(identity).stat().st_size != row['size_bytes']:
            raise ValueError('Stored source size differs from the completed upload')
        last_beat = time.monotonic()
        with self.path(identity).open('rb') as source:
            while data := source.read(1024 * 1024):
                digest.update(data)
                if time.monotonic() - last_beat > 5:
                    self._heartbeat(identity, token)
                    last_beat = time.monotonic()
        if row['rdkit_version'] and row['rdkit_version'] != rdBase.rdkitVersion:
            raise ValueError('RDKit version changed; import the source as a new library version')
        if row['sha256'] and row['sha256'] != digest.hexdigest():
            raise ValueError('Source file changed; import it as a new library version')
        with self.ledger.connect() as db:
            db.execute('UPDATE compound_libraries SET sha256=?,rdkit_version=? WHERE id=? AND token=?',
                       (digest.hexdigest(), rdBase.rdkitVersion, identity, token))
        pending, pending_bytes = [], 0
        for number, record in enumerate(records(self.path(identity), row['filename'], json.loads(row['options']), settings()['max_expanded_bytes']), 1):
            if time.monotonic() - last_beat > 5:
                self._heartbeat(identity, token)
                last_beat = time.monotonic()
            if number <= row['processed']:
                continue
            if number > settings()['max_records']:
                raise ValueError('Source exceeds the configured record allowance')
            source_id, smiles, props, error = record
            canonical_smiles = None
            if error is None:
                try:
                    canonical_smiles = canonical(smiles)
                except (ValueError, TypeError):
                    error = 'invalid_or_disconnected_structure'
            pending.append((number, source_id, smiles, props, error, canonical_smiles))
            pending_bytes += len(smiles) + len(source_id) + len(json.dumps(props))
            if len(pending) == 250 or pending_bytes >= 1_000_000:
                self._commit_records(identity, row['owner'], token, pending)
                pending, pending_bytes = [], 0
        if pending:
            self._commit_records(identity, row['owner'], token, pending)
        with self.locked(identity, row['owner']) as (db, latest):
            if latest['token'] != token:
                raise LibraryConflict('Import cancelled or worker lease superseded')
            if not latest['candidate_count']:
                raise ValueError('No valid connected molecular structures were found; inspect the import records')
            db.execute("UPDATE compound_libraries SET status='ready',token=NULL,lease_until=0,error=NULL WHERE id=?", (identity,))

    def _commit_records(self, identity, owner, token, records):
        with self.locked(identity, owner) as (db, row):
            if row['token'] != token or row['status'] != 'importing':
                raise LibraryConflict('Import cancelled or worker lease superseded')
            count, invalid, duplicates = row['candidate_count'], row['invalid_count'], row['duplicate_count']
            for number, source_id, smiles, props, error, canonical_smiles in records:
                candidate_id = None
                if canonical_smiles is not None:
                    candidate_id = 'mol-' + sha256(canonical_smiles.encode()).hexdigest()[:40]
                    exists = db.execute('SELECT id FROM library_candidates WHERE library_id=? AND id=?', (identity, candidate_id)).fetchone()
                    if exists:
                        duplicates += 1
                        error = 'duplicate_structure'
                    else:
                        count += 1
                        db.execute('INSERT INTO library_candidates(library_id,ordinal,id,smiles) VALUES(?,?,?,?)',
                                   (identity, count, candidate_id, canonical_smiles))
                else:
                    invalid += 1
                db.execute('''INSERT INTO library_records(library_id,record_number,source_id,input_smiles,properties,candidate_id,error)
                              VALUES(?,?,?,?,?,?,?)''', (identity, number, source_id, smiles, json.dumps(props), candidate_id, error))
            db.execute('''UPDATE compound_libraries SET processed=?,candidate_count=?,invalid_count=?,duplicate_count=?,lease_until=? WHERE id=?''',
                       (records[-1][0], count, invalid, duplicates, time.time() + 120, identity))
