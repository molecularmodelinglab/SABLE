---
name: tanimoto-similarity
description: Calculate Morgan/Tanimoto fingerprint similarity for optional library exploration and prefiltering; use MCS coverage for required RBFE eligibility.
---

Use `filter` when fingerprint similarity is requested or the user chooses a cheap
prefilter for a large library. Supply the library's `source_action_id` and explicit
`reference_smiles`, or a small explicit `candidates` list of `{id, smiles}` records.
The optional `minimum_similarity` defaults to 0.60 and may range from 0 to 1.
Scores are compared without rounding. No Tanimoto minimum is required for RBFE.

The calculation uses RDKit Morgan bit fingerprints: radius 2, 2048 bits, bond
types and chirality enabled. Tanimoto is shared on-bits divided by the union of
on-bits. Results retain the reference, fingerprint settings, RDKit version,
per-candidate scores, and exclusion counts. Different fingerprints, protonation
states or tautomers can change scores. Canonicalization does not neutralize,
change tautomers, strip salts or invent stereochemistry. Invalid or disconnected
candidates are excluded; an invalid reference fails the operation.

The result is a new `candidate_library` with unchanged candidate IDs and input
SMILES, inherited constraints, and source provenance. It covers the full recorded
library, including rows omitted from a UI preview, up to 100,000 candidates
(1,000 for explicit input). Empty results stay empty; prior exclusions remain in
their source action.

For RBFE, **`mcs-similarity.filter` is the required eligibility check** before
BayBE selection and Boltz poses. Tanimoto scores cannot establish OpenFE's shared
heavy-atom core coverage: a 0.72 Tanimoto score can still have only 0.56 MCS
coverage. Do not require a Tanimoto cutoff unless the user chooses it. When this
optional prefilter is used, pass its result to MCS and then use the MCS-filtered
library for all adaptive rounds. Each comparison uses the actual fixed RBFE
reference. Neither a fingerprint nor an MCS score guarantees a valid simulation.

A one-candidate reference library may be made with this operation for Boltz
Platform screening; its self-similarity is one.
