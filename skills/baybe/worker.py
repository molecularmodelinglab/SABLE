"""Local BayBE adapter owned by this skill."""
import importlib.metadata


def run(payload):
    from baybe.utils.random import temporary_seed
    from sable_runtime.baybe_engine import recommend_molecules
    options = {
        'optimizer_strategy': payload['strategy'], 'normalize_targets': payload['strategy'] == 'desirability'}
    with temporary_seed(payload['seed']):
        try:
            result = recommend_molecules(
                targets=payload['targets'], batch_size=payload['batch_size'], encoding='ECFP',
                search_space=payload['search_space'], measurement_data=payload['measurements'],
                **options)
        except Exception as error:
            raise RuntimeError(f'Error during Bayesian Optimization process: {error}') from error
    return {'recommended_ids': result, 'version': importlib.metadata.version('baybe')}

