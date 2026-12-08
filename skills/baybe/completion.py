"""Require a current measured ranking when reporting optimized libraries."""


def check(results, evidence):
    from sable_runtime.scoring import prediction_observations
    optimized = {r['library_action_id'] for r in results.values()
                 if r.get('kind') == 'recommendation'}
    for library_id in optimized:
        targets = {target['name'] for r in results.values()
                   if r.get('kind') == 'recommendation' and r.get('library_action_id') == library_id
                   for target in r.get('specification', {}).get('targets', [])}
        measured = {key for key, r in results.items()
                    if not (r.get('kind') == 'free_energy' and r.get('quality_warnings'))
                    and any(batch.get('library_action_id') == library_id
                           and any(not targets or any(value['property'] in targets for value in row['values'])
                                   for row in batch.get('observations', []))
                           for batch in prediction_observations(r))}
        if measured and not any(
            r.get('kind') == 'optimization_report' and r.get('library_action_id') == library_id
            and measured <= set(r.get('measurement_action_ids', []))
            for key, r in results.items() if key in evidence
        ):
            return {'error': 'ranking_required', 'library_action_id': library_id,
                    'measurement_action_ids': sorted(measured),
                    'instruction': 'Call baybe.rank with cumulative measurements and cite its action in finish evidence.'}
    return None
