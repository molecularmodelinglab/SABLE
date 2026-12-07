"""Credential-use queries for legacy runs and current campaign jobs."""
from sqlalchemy import text
from sqlalchemy.orm import Session

from server.models.provider_credential import ProviderCredential
from server.models.provider_job import ProviderJob


LEGACY_ACTIVE_STATUSES = {"pending", "running"}


def credential_has_active_jobs(db: Session, credential: ProviderCredential) -> bool:
    """Check usage while the caller holds the credential row lock until deletion."""
    legacy = db.query(ProviderJob.id).filter(
        ProviderJob.credential_id == credential.id,
        ProviderJob.status.in_(LEGACY_ACTIVE_STATUSES),
    ).first()
    if legacy is not None:
        return True

    # Older installations may not have deployed campaigns yet.
    if db.execute(text("SELECT to_regclass('sable_campaigns.remote_jobs')")).scalar_one() is None:
        return False

    return db.execute(text("""
        SELECT 1
        FROM sable_campaigns.remote_jobs AS job
        JOIN sable_campaigns.campaigns AS campaign ON campaign.id = job.campaign
        WHERE campaign.owner = :owner
          AND split_part(job.credential_ref, ':', 1) = 'saved'
          AND split_part(job.credential_ref, ':', 2) = :provider
          AND split_part(job.credential_ref, ':', 3) = :credential_id
          AND (job.status IN ('queued', 'submitting', 'running', 'cancelling', 'unknown')
               OR (job.status = 'timed_out' AND job.remote_id IS NOT NULL))
        LIMIT 1
    """), {"owner": credential.user_id, "provider": credential.provider,
           "credential_id": str(credential.id)}).first() is not None
