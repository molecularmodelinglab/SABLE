"""Compare recorded, independent self-hosted Boltz predictions."""
import hashlib
import json
import math

from sable_runtime.science import canonical
from sable_runtime.scoring import selected_candidates, validate_scoring_scope


def _prediction(results, action_id):
    result = results.get(action_id, {})
    if result.get('kind') != 'boltz_prediction' or result.get('provider') != 'self_hosted':
        raise ValueError('Expected a completed self-hosted Boltz prediction')
    scope = result['protein_scope_id']
    measurement = result['measurement']
    value = measurement['metrics']['affinity']
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError('Expected a finite native Boltz affinity')
    return scope, measurement, value


def compare(inputs, context):
    """Read both completed actions and retain the role assigned to each reference."""
    target_scope, target, on = _prediction(context.results, inputs['target_action_id'])
    off_scope, off_target, off = _prediction(context.results, inputs['off_target_action_id'])
    if target_scope == off_scope:
        raise ValueError('Use distinct receptor scopes')
    smiles = canonical(target['smiles'])
    if target['id'] != off_target['id'] or smiles != canonical(off_target['smiles']):
        raise ValueError('The two predictions must identify the same ligand')
    delta = off - on
    if not math.isfinite(delta):
        raise ValueError('Predicted selectivity must be finite')
    row = {'id': target['id'], 'smiles': smiles, 'target_affinity': on,
           'off_target_affinity': off, 'boltz_selectivity_log10': delta, **inputs}
    return {'target_scope_id': target_scope, 'off_target_scope_id': off_scope, 'measurement': row}


def collect(inputs, context):
    """Produce complete candidate measurements for one library or recommendation."""
    library_id, candidates = selected_candidates(inputs, context.results)
    by_id = {}
    ordered_scopes = None
    for refs in inputs['pairs']:
        for action_id in refs.values():
            prediction = context.results.get(action_id, {})
            if prediction.get('library_action_id') not in (None, library_id):
                raise ValueError('Prediction belongs to a different library')
        comparison = compare(refs, context)
        scopes = (comparison['target_scope_id'], comparison['off_target_scope_id'])
        if ordered_scopes is not None and scopes != ordered_scopes:
            raise ValueError('Use the same target and off-target in the same order throughout the batch')
        ordered_scopes = scopes
        row = comparison['measurement']
        if row['id'] in by_id:
            raise ValueError('Duplicate ligand in the paired results')
        by_id[row['id']] = row
    if set(by_id) != {candidate['id'] for candidate in candidates}:
        raise ValueError('Provide exactly one completed pair per selected candidate')
    rows = []
    for candidate in candidates:
        row = by_id[candidate['id']]
        if row['smiles'] != canonical(candidate['smiles']):
            raise ValueError('Prediction does not match the recorded candidate structure')
        rows.append(row)

    digest = hashlib.sha256(json.dumps(ordered_scopes).encode()).hexdigest()
    scope = 'boltz-target:pair:' + digest
    validate_scoring_scope(context.results, library_id, scope)
    return {'kind': 'boltz_selectivity', 'library_action_id': library_id,
            'source_action_id': inputs['source_action_id'], 'protein_scope_id': scope,
            'target_scope_id': ordered_scopes[0], 'off_target_scope_id': ordered_scopes[1],
            'measurements': rows}
