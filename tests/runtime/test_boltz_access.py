"""Account access isolation and compatibility of legacy run configuration."""
from hashlib import sha256
import json
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from fastapi import HTTPException
from pydantic import ValidationError
import pytest

from server.schemas.boltz_access import (
    AdminBoltzUserResponse, BoltzSettingsResponse, BoltzSettingsUpdate,
)
from server.schemas.run import (
    BoltzRunConfiguration, CharacterizationRunConfiguration, RunCreateRequest, RunInfo, RunList,
)
from server.services.boltz_access_service import boltz_access_service
from server.services.credential_service import credential_service
from server.services.run_configuration import resolve_run_configuration


@pytest.fixture
def user():
    return SimpleNamespace(id=uuid4(), email='account@example.test', username='researcher',
                           is_active=True, extra_metadata={'unrelated': 'preserved'},
                           has_role=lambda role: False)


# Captured from the unchanged schemas before extraction. An intentional API
# schema change should update these fingerprints after contract review.
@pytest.mark.parametrize('model,expected', [
    (BoltzSettingsUpdate, 'df0de189ababf3d7c18ec5e53b7d092aa2ef975e58fcea3d3a2f1aa5114183ce'),
    (BoltzSettingsResponse, 'fb7993b6bfdfa7ce2afa9c9cbee6bd8662655f0c103ac0bc50a4f98bc9d504a9'),
    (AdminBoltzUserResponse, 'dee1e8ad930de63df7a7fc825463e840bde187eb49ebe774a7e7df00be798369'),
    (RunCreateRequest, 'ccb3395cf07fc3744b7b99e2e68153c56edd003dfb6858c98df0590252455440'),
    (RunInfo, '018982c25c31dc6d090f430481c5e8e567218726762929ecff76573f66c91398'),
    (RunList, '8b47397c7166af48734effe4e5bf6109b129f34c9e197b9a87b586167f07ab63'),
])
def test_account_and_run_json_schemas_are_unchanged(model, expected):
    assert sha256(json.dumps(model.model_json_schema(), sort_keys=True).encode()).hexdigest() == expected


def test_account_and_campaign_access_work_with_run_imports_blocked():
    script = '''
import importlib.abc
import sys
from types import SimpleNamespace
class BlockRunImports(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname in {'server.schemas.run', 'server.services.run_configuration'}:
            raise AssertionError('Legacy run dependency imported: ' + fullname)
sys.meta_path.insert(0, BlockRunImports())
from server.schemas.boltz_access import BoltzSettingsUpdate
from server.services.boltz_access_service import boltz_access_service
from server.services.campaign_credentials import _boltz_selection
user = SimpleNamespace(is_active=True, has_role=lambda role: False, extra_metadata={
    'boltz_self_hosted_access': {'status': 'approved'},
    'boltz_settings': {'provider': 'self_hosted'},
})
assert BoltzSettingsUpdate(provider='self_hosted').execution_preference == 'auto'
assert boltz_access_service.get_settings(user).can_use_self_hosted
assert _boltz_selection(None, user)['boltz_skill_id'] == 'boltz'
assert 'server.schemas.run' not in sys.modules
'''
    result = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


def test_legacy_package_schema_exports_are_preserved():
    import server.schemas as schemas
    for model in (BoltzRunConfiguration, CharacterizationRunConfiguration, RunCreateRequest, RunInfo, RunList):
        assert model.__name__ in dir(schemas)
        assert getattr(schemas, model.__name__) is model


@pytest.mark.parametrize('model', [BoltzSettingsUpdate, BoltzRunConfiguration])
@pytest.mark.parametrize('inputs', [
    {'provider': 'platform'},
    {'provider': 'self_hosted', 'credential_id': str(uuid4())},
    {'provider': 'platform', 'credential_id': str(uuid4()), 'metrics': ['binding_affinity']},
])
def test_account_and_run_options_reject_invalid_provider_combinations(model, inputs):
    with pytest.raises(ValidationError):
        model.model_validate(inputs)


def test_account_access_request_approval_and_denial(user):
    db, reviewer = Mock(), SimpleNamespace(id=uuid4())
    pending = boltz_access_service.request_self_hosted_access(db, user)
    assert pending.access_status == 'pending' and not pending.can_use_self_hosted
    assert boltz_access_service.request_self_hosted_access(db, user) == pending
    db.commit.assert_called_once()

    approved = boltz_access_service.review_request(db, user, reviewer, 'approved')
    assert approved.can_use_self_hosted and approved.provider == 'self_hosted'
    assert approved.metrics == ['binding_affinity']
    denied = boltz_access_service.review_request(db, user, reviewer, 'denied')
    assert denied.access_status == 'denied' and not denied.can_use_self_hosted
    assert denied.provider is None
    assert user.extra_metadata['unrelated'] == 'preserved'
    assert user.extra_metadata['boltz_self_hosted_access']['reviewed_by'] == str(reviewer.id)


@pytest.mark.parametrize('status', ['active', 'invalid', None])
def test_platform_account_selection_requires_an_active_owned_key(user, monkeypatch, status):
    db, key = Mock(), uuid4()
    get_owned = Mock(return_value=None if status is None else SimpleNamespace(status=status))
    monkeypatch.setattr(credential_service, 'get_owned', get_owned)
    payload = BoltzSettingsUpdate(provider='platform', credential_id=key, execution_preference='prediction')
    if status == 'active':
        settings = boltz_access_service.update_settings(db, user, payload)
        assert settings.credential_id == key and settings.provider == 'platform'
        assert settings.execution_preference == 'library_screen'
        assert settings.metrics == ['boltz_binding_confidence', 'boltz_optimization_score', 'boltz_structure_confidence']
        assert user.extra_metadata['unrelated'] == 'preserved'
        db.commit.assert_called_once()
    else:
        with pytest.raises(HTTPException) as error:
            boltz_access_service.update_settings(db, user, payload)
        assert error.value.status_code == 400
        db.commit.assert_not_called()
    get_owned.assert_called_once_with(db, key, user.id)


def test_self_hosted_account_selection_requires_approval(user):
    db = Mock()
    with pytest.raises(HTTPException) as error:
        boltz_access_service.update_settings(db, user, BoltzSettingsUpdate(provider='self_hosted'))
    assert error.value.status_code == 403
    db.commit.assert_not_called()


def test_legacy_run_requires_explicit_provider_selection(user):
    with pytest.raises(HTTPException) as error:
        resolve_run_configuration(Mock(), user)
    assert error.value.status_code == 400
    assert error.value.detail == 'Configure a Boltz provider in Account before starting a run'


@pytest.mark.parametrize('provider', ['self_hosted', 'platform'])
def test_legacy_run_uses_account_defaults(user, monkeypatch, provider):
    db = Mock()
    key = uuid4() if provider == 'platform' else None
    settings = {'provider': provider, 'credential_id': str(key) if key else None,
                'execution_preference': 'prediction',
                'metrics': ['boltz_binding_confidence'] if key else ['binding_affinity']}
    user.extra_metadata.update(boltz_settings=settings, boltz_self_hosted_access={'status': 'approved'})
    get_owned = Mock(return_value=SimpleNamespace(status='active'))
    monkeypatch.setattr(credential_service, 'get_owned', get_owned)
    configuration = resolve_run_configuration(db, user)
    assert configuration.model_dump(mode='json') == {'boltz': settings, 'openfe': None}
    if key:
        get_owned.assert_called_once_with(db, key, user.id)
    else:
        get_owned.assert_not_called()


@pytest.mark.parametrize('provider,revoked_status', [
    ('self_hosted', 'denied'), ('platform', 'invalid'), ('platform', None),
])
def test_legacy_run_preserves_explicit_options_and_rechecks_access(user, monkeypatch, provider, revoked_status):
    db, key = Mock(), uuid4()
    user.extra_metadata['boltz_self_hosted_access'] = {'status': 'approved'}
    get_owned = Mock(return_value=SimpleNamespace(status='active'))
    monkeypatch.setattr(credential_service, 'get_owned', get_owned)
    requested = CharacterizationRunConfiguration(
        boltz=BoltzRunConfiguration(provider=provider, credential_id=key if provider == 'platform' else None),
        openfe={'protocol': 'abfe', 'settings': {'custom': 'preserved'}},
    )
    assert resolve_run_configuration(db, user, requested) is requested
    if provider == 'self_hosted':
        user.extra_metadata['boltz_self_hosted_access']['status'] = revoked_status
    else:
        get_owned.return_value = None if revoked_status is None else SimpleNamespace(status=revoked_status)
    with pytest.raises(HTTPException) as error:
        resolve_run_configuration(db, user, requested)
    assert error.value.status_code == (403 if provider == 'self_hosted' else 400)
    if provider == 'platform':
        get_owned.assert_called_with(db, key, user.id)
