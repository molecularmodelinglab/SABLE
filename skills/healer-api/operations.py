from rdkit import Chem
from sable_runtime.science import canonical, filter_library
from sable_runtime.enumeration import healer_settings, validate_custom_sites, validate_mode_arguments


def enumerate(inputs, context):
    settings = healer_settings(inputs)
    starting = canonical(inputs['starting_smiles'])
    constraints = {'scaffold_smarts': inputs.get('scaffold_smarts'),
                   'property_filters': inputs.get('property_filters', [])}
    filter_library([], starting, constraints)
    mode = settings['mode']
    validate_mode_arguments(inputs, mode)
    sites = inputs.get('reactive_sites')
    if mode == 'SiteHEALER' and not sites:
        raise ValueError('Site enumeration requires explicit reactive atom indices')
    if sites:
        atom_count = Chem.MolFromSmiles(inputs['starting_smiles']).GetNumAtoms()
        if mode != 'SiteHEALER' or any(type(i) is not int or not 0 <= i < atom_count for i in sites):
            raise ValueError('Reactive atom indices must refer to the input structure in SiteHEALER mode')
    if 'custom_sites' in inputs:
        validate_custom_sites(inputs['custom_sites'], Chem.MolFromSmiles(inputs['starting_smiles']), mode)
    if mode == 'SiteHEALER' and any(Chem.MolFromSmarts(pattern) is None for pattern in settings['site_struct_rules']):
        raise ValueError('site_struct_rules must contain valid SMARTS patterns')
    # Freeze the exact provider request before the job is queued. Never resolve
    # mutable host defaults when submitting or polling an existing job.
    request = {'molecule': inputs['starting_smiles'], 'bb_source': settings['stock'],
               **{key: settings[key] for key in ('reaction_tags', 'shuffle_bb_order',
                   'max_evals_per_comp', 'max_products_per_comp', 'max_total_products')}}
    if mode == 'SiteHEALER':
        request.update(reactive_sites=sites, rules=settings['site_rules'], struct_rules=settings['site_struct_rules'])
    else:
        request.update(sim_threshold=settings['sim_threshold'], max_bbs_per_frag=settings['max_bbs_per_frag'],
                       use_fragment_healer=mode == 'FragmentHEALER')
        if mode == 'MoleculeHEALER':
            request.update({key: settings[key] for key in (
                'n_compositions', 'randomize_compositions', 'retro_tree_depth', 'min_frag_size')})
            request.update(random_seed=settings['seed'], custom_sites=inputs.get('custom_sites'))
    # Preserve input atom ordering for SiteHEALER; canonicalize only the result.
    payload = {**inputs, 'constraints': constraints,
               **settings, 'api_request': request}
    return context.submit_job('enumeration', payload)
