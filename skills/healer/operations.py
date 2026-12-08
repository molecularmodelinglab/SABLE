from rdkit import Chem, rdBase
from sable_runtime.science import canonical, filter_library
from sable_runtime.enumeration import healer_settings, validate_custom_sites, validate_mode_arguments, yield_summary


def enumerate_analogs(inputs, context):
    settings = healer_settings(inputs, local=True)
    seed = canonical(inputs['starting_smiles'])
    constraints = {'scaffold_smarts': inputs.get('scaffold_smarts'),
                   'property_filters': inputs.get('property_filters', [])}
    filter_library([], seed, constraints)
    mode = settings['mode']
    validate_mode_arguments(inputs, mode)
    if 'custom_sites' in inputs:
        validate_custom_sites(inputs['custom_sites'], Chem.MolFromSmiles(inputs['starting_smiles']), mode)
        settings['custom_sites'] = inputs['custom_sites']
    if mode == 'SiteHEALER' and any(Chem.MolFromSmarts(pattern) is None for pattern in settings['site_struct_rules']):
        raise ValueError('site_struct_rules must contain valid SMARTS patterns')
    if mode == 'SiteHEALER' and not inputs.get('reactive_sites'):
        raise ValueError('Site enumeration requires explicit reactive atom indices')
    if inputs.get('reactive_sites'):
        if mode != 'SiteHEALER' or any(type(i) is not int or not 0 <= i < Chem.MolFromSmiles(inputs['starting_smiles']).GetNumAtoms() for i in inputs['reactive_sites']):
            raise ValueError('Reactive atom indices must refer to the input structure in SiteHEALER mode')
    payload = {'starting_smiles': inputs['starting_smiles'], **settings,
               'reactive_sites': inputs.get('reactive_sites')}
    generated = context.run_worker('compute', payload)
    candidates, exclusions = filter_library(generated['products'], seed, constraints)
    return {'kind': 'candidate_library', 'starting_smiles': seed, 'candidates': candidates,
            'constraints': constraints, 'exclusions': exclusions,
            'enumeration': yield_summary(settings['max_total_products'], generated.get('source_count', len(generated['products'])), len(generated['products']), candidates, exclusions, generated.get('backend_filtered_count', 0)),
            'provenance': {'tool': 'HEALER', 'version': generated['version'], 'rdkit_version': rdBase.rdkitVersion,
                           **settings,
                           'source_count': len(generated['products']), 'reaction_rows': generated['rows']}}
