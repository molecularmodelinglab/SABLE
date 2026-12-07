"""Resolve and authorize Boltz settings for the legacy run stack."""
from fastapi import HTTPException
from sqlalchemy.orm import Session

from server.models.user import User
from server.schemas.run import BoltzRunConfiguration, CharacterizationRunConfiguration
from server.services.boltz_access_service import boltz_access_service
from server.services.credential_service import credential_service


def resolve_run_configuration(
    db: Session,
    user: User,
    requested: CharacterizationRunConfiguration | None = None,
) -> CharacterizationRunConfiguration:
    if requested is None:
        settings = boltz_access_service.get_settings(user)
        if settings.provider is None:
            raise HTTPException(400, "Configure a Boltz provider in Account before starting a run")
        boltz = BoltzRunConfiguration(
            provider=settings.provider,
            credential_id=settings.credential_id,
            execution_preference=settings.execution_preference,
            metrics=settings.metrics,
        )
        requested = CharacterizationRunConfiguration(boltz=boltz)

    boltz = requested.boltz
    if boltz.provider == "self_hosted":
        if not boltz_access_service.get_settings(user).can_use_self_hosted:
            raise HTTPException(403, "Self-hosted Boltz access has not been approved")
    else:
        credential = credential_service.get_owned(db, boltz.credential_id, user.id)
        if credential is None or credential.status != "active":
            raise HTTPException(400, "An active owned Boltz Platform credential is required")

    return requested
