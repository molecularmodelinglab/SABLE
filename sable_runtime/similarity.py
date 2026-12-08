"""Optional fingerprint similarity; RBFE admission uses common_core instead."""
import math

from rdkit import Chem, DataStructs, rdBase
from rdkit.Chem import rdFingerprintGenerator

from .science import canonical


DEFAULT_MIN_SIMILARITY = 0.60
# Compatibility for older pinned skill packages; current RBFE uses MCS coverage.
RBFE_MIN_SIMILARITY = DEFAULT_MIN_SIMILARITY
MAX_CANDIDATES = 100000
FINGERPRINT = {
    'type': 'Morgan',
    'radius': 2,
    'n_bits': 2048,
    'include_chirality': True,
    'use_bond_types': True,
}


def score_candidates(reference_smiles, candidates, minimum_similarity=DEFAULT_MIN_SIMILARITY):
    """Retain scores >= the cutoff without rounding; invalid structures never pass."""
    if (isinstance(minimum_similarity, bool)
            or not isinstance(minimum_similarity, (int, float))
            or not math.isfinite(minimum_similarity)
            or not 0 <= minimum_similarity <= 1):
        raise ValueError('Minimum similarity must be a finite number between 0 and 1')
    if len(candidates) > MAX_CANDIDATES:
        raise ValueError(f'Similarity filtering supports at most {MAX_CANDIDATES} candidates')
    ids = [candidate['id'] for candidate in candidates]
    if any(not isinstance(value, str) or not value for value in ids) or len(set(ids)) != len(ids):
        raise ValueError('Candidate IDs must be nonempty and unique')
    try:
        reference = canonical(reference_smiles)
    except (TypeError, ValueError):
        raise ValueError('Reference must be a valid, single connected molecular structure') from None
    generator = rdFingerprintGenerator.GetMorganGenerator(
        radius=FINGERPRINT['radius'], fpSize=FINGERPRINT['n_bits'],
        includeChirality=FINGERPRINT['include_chirality'],
        useBondTypes=FINGERPRINT['use_bond_types'],
    )
    reference_fp = generator.GetFingerprint(Chem.MolFromSmiles(reference))
    retained, scores, exclusions = [], [], []
    for candidate in candidates:
        identity = {'candidate_id': candidate['id'], 'input_smiles': candidate['smiles']}
        try:
            smiles = canonical(candidate['smiles'])
        except (TypeError, ValueError):
            exclusions.append({**identity, 'reason': 'invalid_or_disconnected_structure'})
            continue
        fingerprint = generator.GetFingerprint(Chem.MolFromSmiles(smiles))
        score = float(DataStructs.TanimotoSimilarity(reference_fp, fingerprint))
        passes = score >= minimum_similarity
        scores.append({**identity, 'canonical_smiles': smiles, 'similarity': score, 'passes': passes})
        if passes:
            # Preserve both recorded identity and the original molecular representation.
            retained.append({'id': candidate['id'], 'smiles': candidate['smiles']})
        else:
            exclusions.append({**identity, 'reason': 'below_similarity_threshold', 'similarity': score})
    return {
        'candidates': retained,
        'exclusions': exclusions,
        'similarity': {
            'metric': 'Tanimoto', 'reference_smiles': reference,
            'input_reference_smiles': reference_smiles,
            'minimum_similarity': minimum_similarity, 'fingerprint': dict(FINGERPRINT),
            'rdkit_version': rdBase.rdkitVersion, 'scores': scores,
        },
        'summary': {
            'input_count': len(candidates), 'retained_count': len(retained),
            'excluded_count': len(exclusions),
            'below_threshold_count': sum(row['reason'] == 'below_similarity_threshold' for row in exclusions),
            'invalid_count': sum(row['reason'] == 'invalid_or_disconnected_structure' for row in exclusions),
        },
    }
