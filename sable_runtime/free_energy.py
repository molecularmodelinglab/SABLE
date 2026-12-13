"""Bind validated RBFE values to recorded recommendations and comparable calculations."""
from hashlib import sha256
import json
import math

from .science import canonical, resolve_library


RBFE_OBJECTIVE = 'openfe_relative_binding_free_energy'
SCOPE_FIELDS = ('protocol', 'protein_scope_id', 'reference_id', 'reference_smiles',
                'reference_structure_sha256', 'service_scope_id', 'repeats', 'pose', 'network', 'settings')


def service_scope(endpoint):
    if not isinstance(endpoint, str) or not endpoint.startswith(('https://', 'http://')):
        raise ValueError('An OpenFE service binding is required for adaptive RBFE')
    return 'openfe-service:' + sha256(endpoint.rstrip('/').encode()).hexdigest()


def calculation_scope(context):
    conditions = {key: context[key] for key in SCOPE_FIELDS}
    # Preserve hashes for older pinned packages, which did not record a profile.
    if 'execution_profile' in context:
        conditions['execution_profile'] = context['execution_profile']
    return 'openfe-rbfe:' + sha256(json.dumps(conditions, sort_keys=True, allow_nan=False).encode()).hexdigest()


def bind_recommendation(results, action_id, payload, endpoint):
    if payload['protocol'] != 'rbfe':
        raise ValueError('Adaptive OpenFE observations currently require the RBFE protocol')
    recommendation = results.get(action_id)
    if not recommendation or recommendation.get('kind') != 'recommendation' or not recommendation.get('candidates'):
        raise ValueError('Select a nonempty recorded BayBE recommendation')
    targets = recommendation.get('specification', {}).get('targets', [])
    if not any(target.get('name') == RBFE_OBJECTIVE and target.get('mode') == 'MIN' for target in targets):
        raise ValueError('The recommendation must optimize the RBFE objective in MIN mode')
    library_id = recommendation['library_action_id']
    library = resolve_library(results, library_id)
    library_smiles = {row['id']: canonical(row['smiles']) for row in library['candidates']}
    recommended = {row['id']: canonical(row['smiles']) for row in recommendation['candidates']}
    if len(recommended) != len(recommendation['candidates']) or any(
            library_smiles.get(identity) != smiles for identity, smiles in recommended.items()):
        raise ValueError('Recommendation identity differs from its recorded library')
    reference = next(row for row in payload['ligands'] if row['id'] == payload['reference'])
    selected = {row['id']: canonical(row['smiles']) for row in payload['ligands'] if row['id'] != reference['id']}
    if reference['id'] in recommended or selected != recommended:
        raise ValueError('Evaluate exactly the recommended candidates plus a separate fixed reference')
    context = {
        'library_action_id': library_id, 'recommendation_action_id': action_id,
        'candidates': [{'id': identity, 'smiles': smiles} for identity, smiles in recommended.items()],
        'protocol': 'rbfe', 'protein_scope_id': payload['protein_scope_id'],
        'reference_id': reference['id'], 'reference_smiles': canonical(reference['smiles']),
        'reference_structure_sha256': sha256(reference['structure_text'].encode()).hexdigest(),
        'service_scope_id': service_scope(endpoint), 'repeats': payload['repeats'],
        'pose': 'mcs', 'network': 'radial', 'settings': 'provider_defaults',
    }
    if 'execution_profile' in payload:
        context['execution_profile'] = payload['execution_profile']
    context['scope_id'] = calculation_scope(context)
    for previous in results.values():
        prior = previous.get('optimization_context')
        if (prior and prior.get('library_action_id') == library_id
                and prior.get('scope_id') != context['scope_id']):
            raise ValueError('Keep the same RBFE target, reference structure, service, execution profile and calculation settings across rounds')
    return context


def validate_service(payload, endpoint):
    context = payload.get('optimization_context')
    if context and context['service_scope_id'] != service_scope(endpoint):
        raise ValueError('The adaptive RBFE service changed; preserve the recorded calculation scope')
    if context and context.get('execution_profile') != payload.get('execution_profile'):
        raise ValueError('The adaptive RBFE execution profile differs from its recorded calculation scope')


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError('RBFE observations require finite numeric values')
    return value


def rbfe_observations(result):
    context = result.get('optimization_context')
    if not context:
        raise ValueError('Link OpenFE creation to a BayBE recommendation before using its results for optimization')
    if (result.get('protocol') != 'rbfe' or context['protocol'] != 'rbfe'
            or result.get('quantity') != 'reference_relative_binding_free_energy'
            or result.get('units') != 'kcal/mol' or result.get('reference') != context['reference_id']
            or context['scope_id'] != calculation_scope(context)):
        raise ValueError('RBFE protocol, reference, units or calculation scope do not match')
    if result.get('quality_warnings') != []:
        raise ValueError('Quality-failed OpenFE results cannot train the RBFE optimizer')
    candidates = {row['id']: row['smiles'] for row in context['candidates']}
    rows = {row['ligand']: row for row in result['measurements']}
    if len(rows) != len(result['measurements']) or set(rows) - (set(candidates) | {context['reference_id']}):
        raise ValueError('Unexpected or duplicate RBFE measurement identity')
    reference = rows.get(context['reference_id'])
    if reference is None or _number(reference['value']) != 0:
        raise ValueError('RBFE measurements require their zero-valued reference')
    reference_fit = _number(reference['fit_value'])
    observations = []
    for identity, smiles in candidates.items():
        if identity not in rows:
            # Partial collections never invent observations for failed/disconnected candidates.
            continue
        row = rows[identity]
        value = _number(row['value'])
        if not math.isclose(value, _number(row['fit_value']) - reference_fit, rel_tol=1e-12, abs_tol=1e-12):
            raise ValueError('RBFE values must remain relative to the recorded reference')
        observations.append({
            'candidate_id': identity, 'canonical_smiles': canonical(smiles),
            'method': 'OpenFE RBFE', 'method_version': 'service-version-unreported', 'source': 'computed',
            'protein_scope_id': context['protein_scope_id'], 'calculation_scope_id': context['scope_id'],
            'values': [{'property': RBFE_OBJECTIVE, 'value': value, 'unit': 'kcal/mol'}],
        })
    return [{'library_action_id': context['library_action_id'], 'observations': observations,
             'incomplete_ids': sorted(set(candidates) - set(rows)), 'objective_names': [RBFE_OBJECTIVE]}]
