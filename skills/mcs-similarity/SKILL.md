---
name: mcs-similarity
description: Filter enumerated RBFE libraries by OpenFE-compatible maximum common substructure coverage, requiring at least 60% shared heavy atoms before candidate selection and Boltz poses.
---

Use `filter` after enumeration and before BayBE selection or Boltz structure
prediction for RBFE. Supply the recorded library's `source_action_id` and the
actual radial-network `reference_smiles`. For a small explicit set, provide
`candidates` as `{id, smiles}` records instead of a source action.

```json
{"source_action_id": "enumeration", "reference_smiles": "CC(=O)Oc1ccccc1C(=O)O", "min_core_fraction": 0.60}
```

The required metric is **MCS heavy atoms / min(reference heavy atoms, candidate
heavy atoms)**. The minimum is 0.60 inclusive; a user may request a stricter
threshold. Compare unrounded values. A 16-atom core against a 27-heavy-atom
smaller molecule is 16/27 = 0.5926 and fails. Raising the minimum excludes more
molecules. Morgan/Tanimoto measures shared fingerprint features and cannot
establish this coverage, even at a higher numerical cutoff.

Matching follows the OpenFE common-core gate: RDKit FMCS with element and bond
order comparison, ring-to-ring matching, complete rings, and no partial-ring
core. Explicit hydrogens are removed for the search. The result records core
SMARTS, heavy-atom counts, both directional coverages, perturbed atom count,
ring-break status, settings, and RDKit version. Chirality is preserved in the
recorded structures but is not a matching constraint in this OpenFE MCS search.
No tautomer, protonation, charge or stereochemistry standardization is applied.

Return and use the new `candidate_library` action ID for all BayBE rounds and
scorers. IDs, input SMILES, inherited constraints and source provenance remain
unchanged. Keep the same reference and library throughout optimization. An empty
result stays empty; report why candidates failed and revise enumeration rather
than lower the required core threshold. ABFE and SepTop do not require this RBFE
gate. A one-candidate reference library can also be made with this operation.

Tanimoto is optional for chemical exploration or a cheap prefilter explicitly
chosen by the user; do not apply a hidden Tanimoto cutoff to RBFE eligibility.
When replacing an older Tanimoto-only workflow, screen the original enumeration:
previously discarded compounds may pass MCS and should remain available unless
the user chooses to retain the fingerprint cutoff.
If it is used, apply MCS to its retained library afterward. Always do MCS screening
before spending on poses. A failed existing batch needs revised selection from
an eligible library, not repeated Boltz predictions of the same rejected ligands.

MCS costs more than fingerprints. Each search has a 10-second limit and the
operation a 90-second calculation budget inside a 120-second worker. Per-pair
timeouts are reported as unassessed exclusions, never as a measured low score.
Exceeding the total budget fails the operation instead of returning a silently
truncated library; use a smaller recorded library or an explicitly chosen cheap
prefilter. The full recorded library is processed, including rows hidden by UI
previews, up to 100,000 candidates (1,000 for explicit input).

Passing this filter establishes the shared-core requirement only. Atom mapping,
charge handling, stereochemical transformations, poses, parameterization and
simulation quality still undergo OpenFE checks. The service repeats its gate on
prepared molecules; different chemistry or RDKit settings can change its result.
