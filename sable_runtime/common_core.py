"""Bounded heavy-atom common-core screening using OpenFE's RDKit MCS rules."""
import math
import time

from rdkit import Chem, rdBase
from rdkit.Chem import rdFMCS

from .science import canonical


RBFE_MIN_CORE_FRACTION = 0.60
MCS_TIMEOUT_SECONDS = 10
BATCH_TIMEOUT_SECONDS = 90
MAX_CANDIDATES = 100000
MCS_SETTINGS = {
    'atom_compare': 'elements', 'bond_compare': 'order', 'maximize_bonds': True,
    'ring_matches_ring_only': True, 'complete_rings_only': True,
    'match_valences': False, 'match_chiral_tag': False,
    'timeout_seconds': MCS_TIMEOUT_SECONDS,
}


def _breaks_ring(molecule, match):
    covered = set(match)
    return any(1 < len(covered.intersection(ring)) < len(ring)
               for ring in molecule.GetRingInfo().AtomRings())


def _core(reference, candidate):
    result = rdFMCS.FindMCS(
        [Chem.RemoveHs(reference), Chem.RemoveHs(candidate)],
        atomCompare=rdFMCS.AtomCompare.CompareElements,
        bondCompare=rdFMCS.BondCompare.CompareOrder, maximizeBonds=True,
        ringMatchesRingOnly=True, completeRingsOnly=True,
        matchValences=False, matchChiralTag=False, timeout=MCS_TIMEOUT_SECONDS,
    )
    if result.canceled:
        # An unfinished search is not evidence that no acceptable core exists.
        return None
    pattern = result.queryMol
    reference_match = reference.GetSubstructMatch(pattern) if pattern is not None else ()
    candidate_match = candidate.GetSubstructMatch(pattern) if pattern is not None else ()
    size = sum(candidate.GetAtomWithIdx(index).GetAtomicNum() > 1 for index in candidate_match)
    reference_heavy = reference.GetNumHeavyAtoms()
    candidate_heavy = candidate.GetNumHeavyAtoms()
    return {
        'core_atoms': size, 'core_smarts': result.smartsString,
        'reference_heavy_atoms': reference_heavy, 'candidate_heavy_atoms': candidate_heavy,
        'core_fraction': size / min(reference_heavy, candidate_heavy),
        'reference_coverage': size / reference_heavy, 'candidate_coverage': size / candidate_heavy,
        'perturbed_atoms': reference_heavy + candidate_heavy - 2 * size,
        'breaks_ring': _breaks_ring(reference, reference_match) or _breaks_ring(candidate, candidate_match),
    }


def score_candidates(reference_smiles, candidates, min_core_fraction=RBFE_MIN_CORE_FRACTION):
    if (isinstance(min_core_fraction, bool) or not isinstance(min_core_fraction, (int, float))
            or not math.isfinite(min_core_fraction) or not RBFE_MIN_CORE_FRACTION <= min_core_fraction <= 1):
        raise ValueError('Minimum RBFE core fraction must be between 0.60 and 1')
    if len(candidates) > MAX_CANDIDATES:
        raise ValueError(f'MCS filtering supports at most {MAX_CANDIDATES} candidates')
    identities = [row['id'] for row in candidates]
    if any(not isinstance(identity, str) or not identity for identity in identities) or len(set(identities)) != len(identities):
        raise ValueError('Candidate IDs must be nonempty and unique')
    try:
        reference_smiles_canonical = canonical(reference_smiles)
        reference = Chem.MolFromSmiles(reference_smiles)
        if not reference.GetNumHeavyAtoms():
            raise ValueError()
    except (TypeError, ValueError):
        raise ValueError('Reference must be one valid connected structure containing heavy atoms') from None
    deadline = time.monotonic() + BATCH_TIMEOUT_SECONDS
    scores, retained, exclusions = [], [], []
    cache = {}
    for row in candidates:
        identity = {'candidate_id': row['id'], 'input_smiles': row['smiles']}
        try:
            smiles = canonical(row['smiles'])
            molecule = Chem.MolFromSmiles(row['smiles'])
            if not molecule.GetNumHeavyAtoms():
                raise ValueError()
        except (TypeError, ValueError):
            exclusions.append({**identity, 'reason': 'invalid_or_disconnected_structure'})
            continue
        # Keep input atom order for tied MCS matches, as the provider does.
        cache_key = row['smiles']
        if time.monotonic() >= deadline or (cache_key not in cache and time.monotonic() + MCS_TIMEOUT_SECONDS > deadline):
            # Do not silently make a truncated, order-dependent optimization library.
            raise ValueError('MCS screening exceeded its 90-second calculation budget; use a smaller '
                             'recorded library or an explicitly chosen optional Tanimoto prefilter')
        if cache_key not in cache:
            cache[cache_key] = _core(reference, molecule)
        core = cache[cache_key]
        if core is None:
            exclusions.append({**identity, 'reason': 'mcs_timeout'})
            continue
        reason = ('no_common_core' if core['core_atoms'] == 0 else
                  'below_core_fraction' if core['core_fraction'] < min_core_fraction else
                  'ring_break' if core['breaks_ring'] else None)
        scores.append({**identity, 'canonical_smiles': smiles, **core, 'passes': reason is None})
        if reason:
            exclusions.append({**identity, 'reason': reason, 'core_fraction': core['core_fraction'],
                               'core_atoms': core['core_atoms']})
        else:
            retained.append({'id': row['id'], 'smiles': row['smiles']})
    counts = {reason: sum(row['reason'] == reason for row in exclusions) for reason in (
        'invalid_or_disconnected_structure', 'mcs_timeout', 'no_common_core', 'below_core_fraction', 'ring_break')}
    return {
        'candidates': retained, 'exclusions': exclusions,
        'similarity': {'metric': 'MCS coverage', 'reference_smiles': reference_smiles_canonical,
            'input_reference_smiles': reference_smiles, 'min_core_fraction': min_core_fraction,
            'denominator': 'smaller_molecule_heavy_atoms', 'settings': dict(MCS_SETTINGS),
            'rdkit_version': rdBase.rdkitVersion, 'scores': scores},
        'summary': {'input_count': len(candidates), 'retained_count': len(retained),
            'excluded_count': len(exclusions), 'below_threshold_count': counts['below_core_fraction'],
            'invalid_count': counts['invalid_or_disconnected_structure'], 'timeout_count': counts['mcs_timeout'],
            'no_core_count': counts['no_common_core'], 'ring_break_count': counts['ring_break']},
    }
