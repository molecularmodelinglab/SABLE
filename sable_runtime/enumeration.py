"""Resolve enumeration breadth independently of downstream evaluation budgets."""
from collections import Counter
from .healer_config import load_healer_config, SharedDefaults


def _integer(value, name, maximum):
    if type(value) is not int or not 1 <= value <= maximum:
        raise ValueError(f'{name} must be an integer between 1 and {maximum}')
    return value


def enumeration_settings(inputs, *, config=None):
    """Resolve explicit breadth arguments within the configured product ceiling."""
    config = config or load_healer_config()
    ceiling = config.limits.max_total_products
    products = inputs.get('max_total_products')
    if products is None:
        products = config.defaults.max_total_products
    compositions = inputs.get('n_compositions')
    if compositions is None:
        compositions = config.defaults.n_compositions
    blocks = inputs.get('max_bbs_per_frag')
    if blocks is None:
        blocks = config.defaults.max_bbs_per_frag
    if type(blocks) is not int or not -1 <= blocks <= 100:
        raise ValueError('max_bbs_per_frag must be an integer between -1 and 100')
    return {'max_total_products': _integer(products, 'max_total_products', ceiling),
            'n_compositions': _integer(compositions, 'n_compositions', 1000),
            'max_bbs_per_frag': blocks}


def healer_settings(inputs, *, local=False):
    """Resolve once in the host; workers and remote jobs consume this snapshot."""
    config = load_healer_config()
    shared = config.defaults.model_dump()
    shared.update(enumeration_settings(inputs, config=config))
    for name in SharedDefaults.model_fields:
        if name not in {'stock', 'max_total_products', 'n_compositions', 'max_bbs_per_frag'} and name in inputs:
            shared[name] = inputs[name]
    settings = SharedDefaults.model_validate(shared).model_dump()
    if local:
        settings['local'] = config.local.model_dump()
    return settings


def validate_custom_sites(sites, molecule, mode):
    """Custom cuts use atom indices from the supplied structure, before canonicalization."""
    if mode != 'MoleculeHEALER' or not isinstance(sites, list) or not 1 <= len(sites) <= 16:
        raise ValueError('custom_sites requires 1–16 bond pairs in MoleculeHEALER mode')
    seen = set()
    for pair in sites:
        if not isinstance(pair, list) or len(pair) != 2 or any(
            type(i) is not int or not 0 <= i < molecule.GetNumAtoms() for i in pair
        ) or pair[0] == pair[1] or molecule.GetBondBetweenAtoms(*pair) is None:
            raise ValueError('custom_sites must identify bonds in the input structure')
        bond = tuple(sorted(pair))
        if bond in seen:
            raise ValueError('custom_sites contains a duplicate bond')
        seen.add(bond)


def validate_mode_arguments(inputs, mode):
    """Reject explicitly requested controls the selected HEALER mode ignores."""
    decomposition = {'n_compositions', 'randomize_compositions', 'seed',
                     'retro_tree_depth', 'min_frag_size', 'custom_sites'}
    if mode == 'SiteHEALER':
        unused = decomposition | {'sim_threshold', 'max_bbs_per_frag'}
    else:
        unused = {'site_rules', 'site_struct_rules'}
        if mode == 'FragmentHEALER':
            unused |= decomposition
    supplied = unused.intersection(inputs)
    if supplied:
        raise ValueError(f'Arguments do not apply to {mode}: {", ".join(sorted(supplied))}')


def yield_summary(cap, source_count, considered_count, candidates, exclusions, backend_filtered_count=0):
    """Describe count reductions without promising an exact library yield."""
    return {'requested_product_cap': cap, 'source_count': source_count,
            'considered_count': considered_count, 'eligible_count': len(candidates),
            'excluded_count': len(exclusions), 'backend_filtered_count': backend_filtered_count,
            'truncated_count': max(0, source_count - backend_filtered_count - considered_count),
            'capacity_reached': source_count >= cap,
            'exclusion_counts': dict(Counter(row['reason'] for row in exclusions))}
