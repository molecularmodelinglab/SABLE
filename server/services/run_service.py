"""Read-only access to historical optimization runs."""

from typing import Optional, List, Dict
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import DetachedInstanceError
from sqlalchemy import desc

from server.models.run import Run as RunModel, RunLog
from server.schemas.run import RunInfo


class RunService:
    """Service for reading historical optimization runs."""

    def get_run(
        self,
        db: Session,
        run_id: str,
        user_id: Optional[str] = None
    ) -> Optional[RunModel]:
        """Get a run by ID.

        Args:
            db: Database session
            run_id: Run identifier
            user_id: Optional user ID filter

        Returns:
            Run model or None
        """
        query = db.query(RunModel).filter(RunModel.id == run_id)

        if user_id:
            query = query.filter(RunModel.user_id == user_id)

        return query.first()

    def list_runs(
        self,
        db: Session,
        user_id: str,
        limit: int = 100,
        offset: int = 0
    ) -> List[RunModel]:
        """List runs for a user.

        Args:
            db: Database session
            user_id: User UUID
            limit: Maximum number of runs to return
            offset: Offset for pagination

        Returns:
            List of run models
        """
        return db.query(RunModel).filter(
            RunModel.user_id == user_id
        ).order_by(
            desc(RunModel.created_at)
        ).limit(limit).offset(offset).all()

    def list_runs_for_admin(self, db: Session, *, limit: int = 100, offset: int = 0) -> list[RunModel]:
        """List runs across all users for administrative views."""
        query = db.query(RunModel).order_by(RunModel.created_at.desc())
        if offset:
            query = query.offset(offset)
        if limit:
            query = query.limit(limit)
        return query.all()

    def get_run_logs(
        self,
        db: Session,
        run_id: str,
        limit: Optional[int] = None,
        level: Optional[str] = None
    ) -> List[RunLog]:
        """Get logs for a run.

        Args:
            db: Database session
            run_id: Run identifier
            limit: Optional limit
            level: Optional level filter

        Returns:
            List of log entries
        """
        query = db.query(RunLog).filter(RunLog.run_id == run_id)

        if level:
            query = query.filter(RunLog.level == level)

        query = query.order_by(RunLog.timestamp)

        if limit:
            query = query.limit(limit)

        return query.all()

    def run_to_info(
        self,
        run: RunModel,
        summary_available: bool = False,
        results_available: bool = False,
        paths: Optional[Dict[str, str]] = None
    ) -> RunInfo:
        """Convert run model to RunInfo schema.

        Args:
            run: Run model
            summary_available: Whether summary is available
            results_available: Whether results are available
            paths: File paths

        Returns:
            RunInfo schema
        """
        # Get user info if available
        username = None
        user_obj = None
        if isinstance(getattr(run, "__dict__", {}), dict):
            user_obj = run.__dict__.get("user")

        if user_obj is not None:
            try:
                username = user_obj.username
            except DetachedInstanceError:
                username = None

        metadata = run.extra_metadata if isinstance(run.extra_metadata, dict) else {}

        return RunInfo(
            id=run.id,
            status=run.status,
            created_at=run.created_at,
            updated_at=run.updated_at,
            prompt=getattr(run, "prompt", None),
            exit_reason=run.exit_reason,
            summary_available=summary_available,
            results_available=results_available,
            paths=paths or metadata.get("paths", {}),
            note=run.note,
            user_id=str(run.user_id),
            username=username,
            session_id=None,  # Deprecated
            starting_molecules=run.starting_molecules or []
        )

# Global run service instance
run_service = RunService()
