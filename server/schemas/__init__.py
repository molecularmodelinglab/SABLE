"""Pydantic schemas for API requests and responses."""

from server.schemas.auth import (
    LoginRequest,
    LoginResponse,
    UserRegisterRequest,
    UserLoginRequest,
    UserLoginResponse,
    UserResponse,
    SessionResponse,
    PasswordChangeRequest,
)
from server.schemas.provider_credential import (
    ProviderCredentialCreate,
    ProviderCredentialResponse,
    ProviderCredentialUpdate,
)
from server.schemas.provider_job import ProviderJobResponse
from server.schemas.admin import (
    AdminAnalyticsSummary,
    AuditEventCount,
    AuditMetrics,
    DailyCount,
    SessionMetrics,
    StatusBreakdown,
    UserMetrics,
)
from server.schemas.conversation import (
    ConversationState,
    OptimizationMode,
    TargetProperty,
    ConversationContext,
    ConversationStartRequest,
    ConversationMessageRequest,
    ConversationResponse,
    ConversationConfirmRequest,
    ConversationCreateRunResponse,
    ConversationListResponse,
)

# Preserve package-level legacy imports without loading run models for accounts.
_RUN_SCHEMAS = {
    "BoltzRunConfiguration", "CharacterizationRunConfiguration",
    "RunCreateRequest", "RunInfo", "RunList",
}


def __getattr__(name):
    if name in _RUN_SCHEMAS:
        from importlib import import_module
        value = getattr(import_module("server.schemas.run"), name)
        globals()[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__():
    return sorted(set(globals()) | _RUN_SCHEMAS)


__all__ = [
    "LoginRequest",
    "LoginResponse",
    "UserRegisterRequest",
    "UserLoginRequest",
    "UserLoginResponse",
    "UserResponse",
    "SessionResponse",
    "PasswordChangeRequest",
    "RunCreateRequest",
    "BoltzRunConfiguration",
    "CharacterizationRunConfiguration",
    "RunInfo",
    "RunList",
    "ProviderCredentialCreate",
    "ProviderCredentialResponse",
    "ProviderCredentialUpdate",
    "ProviderJobResponse",
    "AdminAnalyticsSummary",
    "AuditEventCount",
    "AuditMetrics",
    "DailyCount",
    "SessionMetrics",
    "StatusBreakdown",
    "UserMetrics",
    "ConversationState",
    "OptimizationMode",
    "TargetProperty",
    "ConversationContext",
    "ConversationStartRequest",
    "ConversationMessageRequest",
    "ConversationResponse",
    "ConversationConfirmRequest",
    "ConversationCreateRunResponse",
    "ConversationListResponse",
]
