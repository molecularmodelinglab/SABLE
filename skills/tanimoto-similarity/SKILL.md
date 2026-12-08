---
name: tanimoto-similarity
description: Calculate reference-relative Tanimoto similarity and filter enumerated candidate libraries before RBFE, retaining compounds with scores of at least 0.60.
---

Use `filter` after enumeration and before selecting or preparing compounds for RBFE. Supply the enumeration's `source_action_id` and the explicit RBFE `reference_smiles`. Compare to the ligand that will be the center of the radial RBFE network; do not assume a different enumeration seed is the reference. For a small explicit set, supply `candidates` as `{id, smiles}` records instead of a source action.

The default `minimum_similarity` is **0.60**, inclusive. Values are fractions from 0 to 1, not percentages. RBFE requires at least 0.60; use a stricter cutoff when requested, and do not lower it to fill a batch. The operation also supports other cutoffs for non-RBFE similarity analysis. Example:

```json
{"source_action_id": "enumerated-library", "reference_smiles": "CC(=O)Oc1ccccc1C(=O)O", "minimum_similarity": 0.60}
```

The calculation uses RDKit Morgan **bit fingerprints**, radius 2 (ECFP4 connectivity), 2048 bits, bond types and chirality enabled. Tanimoto is the number of shared on-bits divided by the number of bits set in either fingerprint. Scores are compared without rounding. Results retain the reference, fingerprint settings, RDKit version, per-candidate scores, and exclusion counts. Different fingerprints, protonation states, or tautomer choices can produce different scores. Structures are canonicalized without neutralizing, changing tautomers, stripping salts, or inventing stereochemistry. Invalid and disconnected structures are excluded explicitly; an invalid reference fails the operation.

The result is a new `candidate_library` containing only passing candidates, with unchanged IDs and input SMILES, inherited constraints, and a reference to the original action. Filtering covers the full recorded library, even when the model sees a truncated preview (up to 100,000 recorded candidates; 1,000 explicit candidates). Empty libraries remain empty. Previous enumeration exclusions stay in the source action; this result's exclusions describe this filtering step.

Pass the **filter action ID** as `library_action_id` to BayBE or as `source_action_id` to scoring tools. Filter once before starting optimization and keep that library reference throughout the rounds. For RBFE from SMILES, run Boltz for the selected batch and the reusable reference, then call OpenFE `create_from_boltz` with the completed structure actions and that same reference. For adaptive RBFE, also pass the BayBE `recommendation_action_id`; its objective is `openfe_relative_binding_free_energy` MIN and its measurement sources are completed OpenFE collections. Use OpenFE `create` only when suitable aligned coordinates were already supplied. If none pass, report the counts and request revised enumeration constraints; do not silently restore excluded candidates. A changed RBFE reference requires refiltering and a new optimization rather than mixing reference-relative values.

A score of 0.60 is a screening threshold, not a guarantee of a usable atom mapping or converged free energies. Similarity to the reference does not establish that every candidate pair is mutually similar. OpenFE's radial RBFE submission checks each candidate-reference pair again before queueing; atom mapping, common scaffold, charge/protonation, bound-pose alignment, and simulation quality still require their own checks. Do not impose this RBFE cutoff on ABFE or SepTop.
