"""Local HEALER adapter owned by this skill."""
import importlib.metadata
import json


def run(payload):
    from sable_runtime.healer_engine import create_enumerator, enumerate_molecules
    # All deployment settings arrive resolved; never reload configuration here.
    options = payload['local']
    enumerator = create_enumerator(
        healer_mode=payload['mode'], bb_source=payload['stock'],
        reaction_tags=payload['reaction_tags'], max_bbs_per_frag=payload['max_bbs_per_frag'],
        sim_threshold=payload['sim_threshold'], verbose=options['verbose'],
        site_rules=payload['site_rules'], site_struct_rules=payload['site_struct_rules'],
        shuffle_bb_order=payload['shuffle_bb_order'])
    products = enumerate_molecules(
        enumerator, healer_mode=payload['mode'], bb_source=payload['stock'],
        molecule=payload['starting_smiles'], n_compositions=payload['n_compositions'],
        max_total_products=payload['max_total_products'], max_evals_per_comp=payload['max_evals_per_comp'],
        max_products_per_comp=payload['max_products_per_comp'],
        randomize_compositions=payload['randomize_compositions'],
        retro_tree_depth=payload['retro_tree_depth'], min_frag_size=payload['min_frag_size'],
        min_similarity=options['min_similarity'],
        custom_split_sites=[[tuple(pair) for pair in payload['custom_sites']]] if payload.get('custom_sites') else None,
        random_seed=payload['seed'], reactive_sites=payload.get('reactive_sites'))
    frame = enumerator.get_results(calc_similarity=True, calc_properties=False)
    if not products:
        return {'products': [], 'rows': [], 'source_count': len(frame), 'backend_filtered_count': len(frame), 'version': importlib.metadata.version('mol-healer')}
    rows = json.loads(frame.head(payload['max_total_products']).to_json(orient='records'))
    return {'products': list(products.values())[:payload['max_total_products']], 'rows': rows,
            'source_count': len(frame), 'backend_filtered_count': max(0, len(frame) - len(products)),
            'version': importlib.metadata.version('mol-healer')}

