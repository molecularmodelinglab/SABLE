"""Local HEALER adapter owned by this skill."""
import importlib.metadata
import json


def run(payload):
    from sable_runtime.healer_engine import create_enumerator, enumerate_molecules
    enumerator = create_enumerator(
        healer_mode=payload['mode'], bb_source=payload['stock'],
        reaction_tags=payload['reaction_tags'], max_bbs_per_frag=payload['max_bbs_per_frag'])
    products = enumerate_molecules(
        enumerator, healer_mode=payload['mode'], bb_source=payload['stock'],
        molecule=payload['starting_smiles'], n_compositions=payload['n_compositions'],
        max_total_products=payload['max_total_products'], max_evals_per_comp=5_000_000,
        random_seed=payload['seed'], reactive_sites=payload.get('reactive_sites'))
    frame = enumerator.get_results(calc_similarity=True, calc_properties=False)
    if not products:
        return {'products': [], 'rows': [], 'source_count': len(frame), 'backend_filtered_count': len(frame), 'version': importlib.metadata.version('mol-healer')}
    rows = json.loads(frame.head(payload['max_total_products']).to_json(orient='records'))
    return {'products': list(products.values())[:payload['max_total_products']], 'rows': rows,
            'source_count': len(frame), 'backend_filtered_count': max(0, len(frame) - len(products)),
            'version': importlib.metadata.version('mol-healer')}

