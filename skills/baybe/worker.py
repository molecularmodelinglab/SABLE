"""Local BayBE adapter owned by this skill."""
import importlib.metadata


def run(payload):
    from baybe.settings import Settings
    from sable_runtime.baybe_engine import DEFAULT_ENCODING, recommend_molecules, resolve_strategy
    strategy = resolve_strategy(payload['targets'], payload.get('strategy'))
    options = {
        'optimizer_strategy': strategy, 'normalize_targets': strategy == 'desirability'}
    with Settings(random_seed=payload['seed']):
        try:
            result = recommend_molecules(
                targets=payload['targets'], batch_size=payload['batch_size'], encoding=payload.get('encoding', DEFAULT_ENCODING),
                search_space=payload['search_space'], measurement_data=payload['measurements'],
                active_ligand_ids=payload.get('active_ligand_ids'),
                **options)
        except Exception as error:
            raise RuntimeError(f'Error during Bayesian Optimization process: {error}') from error
    return {'recommended_ids': result, 'version': importlib.metadata.version('baybe')}

