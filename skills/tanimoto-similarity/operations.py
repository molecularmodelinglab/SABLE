"""Filter recorded candidate libraries while preserving identities and constraints."""
from copy import deepcopy

from sable_runtime.science import resolve_library
from sable_runtime.similarity import DEFAULT_MIN_SIMILARITY


def filter_candidates(inputs, context):
    source_id = inputs.get('source_action_id')
    source = resolve_library(context.results, source_id) if source_id is not None else None
    candidates = source['candidates'] if source is not None else inputs['candidates']
    result = context.run_worker('compute', {
        'reference_smiles': inputs['reference_smiles'], 'candidates': candidates,
        'minimum_similarity': inputs.get('minimum_similarity', DEFAULT_MIN_SIMILARITY),
    })
    # Keep the established constraint contract accepted by downstream ranking.
    # This step's reference and cutoff are recorded separately in `similarity`.
    defaults = {'scaffold_smarts': None, 'property_filters': []}
    constraints = deepcopy(source.get('constraints', defaults) if source is not None else defaults)
    return {
        'kind': 'candidate_library',
        'starting_smiles': source.get('starting_smiles', result['similarity']['reference_smiles'])
                           if source is not None else result['similarity']['reference_smiles'],
        'constraints': constraints,
        'provenance': {'tool': 'RDKit', 'version': result['similarity']['rdkit_version'],
                       'source_action_id': source_id},
        **result,
    }
