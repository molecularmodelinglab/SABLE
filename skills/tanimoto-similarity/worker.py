"""Calculate similarity in a bounded scientific worker."""
from sable_runtime.similarity import score_candidates


def run(payload):
    return score_candidates(payload['reference_smiles'], payload['candidates'], payload['minimum_similarity'])
