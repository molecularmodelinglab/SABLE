"""Persist reusable imported compound libraries and bounded optimization pools."""
from alembic import op

revision = 'b3d5f7091a24'
down_revision = 'a2c4e6f80913'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('SET LOCAL search_path TO sable_campaigns, public')
    op.execute('''CREATE TABLE compound_libraries (
        id TEXT PRIMARY KEY, owner UUID REFERENCES public.users(id) ON DELETE CASCADE NOT NULL, name TEXT NOT NULL,
        filename TEXT NOT NULL, size_bytes BIGINT NOT NULL, uploaded_bytes BIGINT NOT NULL DEFAULT 0,
        status TEXT NOT NULL, options TEXT NOT NULL, sha256 TEXT, rdkit_version TEXT,
        processed BIGINT NOT NULL DEFAULT 0, candidate_count BIGINT NOT NULL DEFAULT 0,
        invalid_count BIGINT NOT NULL DEFAULT 0, duplicate_count BIGINT NOT NULL DEFAULT 0,
        error TEXT, token TEXT, lease_until DOUBLE PRECISION NOT NULL DEFAULT 0,
        created DOUBLE PRECISION NOT NULL)''')
    op.execute('CREATE INDEX compound_library_owner ON compound_libraries(owner,created,id)')
    op.execute('CREATE INDEX compound_library_queue ON compound_libraries(status,lease_until,created)')
    op.execute('''CREATE TABLE library_candidates (
        library_id TEXT NOT NULL REFERENCES compound_libraries(id) ON DELETE CASCADE,
        ordinal BIGINT NOT NULL, id TEXT NOT NULL, smiles TEXT NOT NULL,
        PRIMARY KEY(library_id,id), UNIQUE(library_id,ordinal))''')
    op.execute('''CREATE TABLE library_records (
        library_id TEXT NOT NULL REFERENCES compound_libraries(id) ON DELETE CASCADE,
        record_number BIGINT NOT NULL, source_id TEXT NOT NULL, input_smiles TEXT NOT NULL,
        properties TEXT NOT NULL, candidate_id TEXT, error TEXT,
        PRIMARY KEY(library_id,record_number))''')
    op.execute('''CREATE TABLE library_pools (
        id TEXT PRIMARY KEY, library_id TEXT NOT NULL REFERENCES compound_libraries(id),
        owner UUID REFERENCES public.users(id) ON DELETE CASCADE NOT NULL, method TEXT NOT NULL, seed INTEGER NOT NULL,
        candidate_count INTEGER NOT NULL, ordinals TEXT NOT NULL)''')


def downgrade():
    for name in ('library_pools', 'library_records', 'library_candidates', 'compound_libraries'):
        op.execute(f'DROP TABLE sable_campaigns.{name}')
