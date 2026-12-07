"""Retained migration history for legacy dispatch records."""
from server.database import Base, engine
from server.models.run_dispatch import RunDispatch, SchedulerState


def test_dispatch_migration_upgrade_downgrade_matches_models():
    from alembic.autogenerate import compare_metadata
    from alembic.config import Config
    from alembic.migration import MigrationContext
    from alembic.operations import Operations
    from alembic.script import ScriptDirectory
    from sqlalchemy import inspect

    revision = ScriptDirectory.from_config(Config("/suite/alembic.ini")).get_revision("9c5d2e71b804")
    assert revision.down_revision == "4f3b10a792ce"
    names = {RunDispatch.__tablename__, SchedulerState.__tablename__}
    # All DDL is rolled back, including the baseline-table drops, on this disposable DB.
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            RunDispatch.__table__.drop(connection)
            SchedulerState.__table__.drop(connection)
            context = MigrationContext.configure(connection, opts={
                "compare_type": True,
                "compare_server_default": True,
                "include_object": lambda obj, name, type_, reflected, compare_to: (
                    name in names if type_ == "table" else True
                ),
            })
            with Operations.context(context):
                revision.module.upgrade()
            assert compare_metadata(context, Base.metadata) == []
            inspector = inspect(connection)
            assert {item["name"] for item in inspector.get_check_constraints("run_scheduler_state")} == {
                "ck_run_scheduler_singleton", "ck_run_scheduler_positive_limit",
            }
            assert {item["name"] for item in inspector.get_check_constraints("run_dispatches")} == {"ck_run_dispatch_state"}
            assert inspector.get_pk_constraint("run_dispatches")["constrained_columns"] == ["run_id"]
            foreign_key, = inspector.get_foreign_keys("run_dispatches")
            assert foreign_key["referred_table"] == "runs"
            assert foreign_key["options"]["ondelete"] == "CASCADE"
            with Operations.context(context):
                revision.module.downgrade()
            assert names.isdisjoint(inspect(connection).get_table_names())
            assert "runs" in inspect(connection).get_table_names()
        finally:
            transaction.rollback()
