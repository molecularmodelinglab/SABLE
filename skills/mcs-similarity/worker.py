"""Run common-core screening in a bounded scientific worker."""
from sable_runtime.common_core import score_candidates


def run(payload):
    return score_candidates(payload['reference_smiles'], payload['candidates'], payload['min_core_fraction'])
