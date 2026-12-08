---
name: hit-to-lead
description: Plan constrained analogue exploration using enumeration, objective-specific scoring and Bayesian optimization.
---

Use this workflow when a user wants to explore or optimize analogues. It composes installed operations and has no executable operation of its own.

Establish explicit starting SMILES, objectives, preserved scaffold or sites, hard property constraints, and a small evaluation budget. Clarify unsupported activity/solubility claims rather than substituting convenient descriptor proxies. Load an available enumeration skill (`healer` for local execution or `healer-api` for the configured service), the relevant scoring skill and BayBE for their contracts. Remote job receipts are pending work; use the resolved candidate library after the runtime resumes the campaign.

A typical campaign is:

1. Evaluate the starting molecule separately if improvement will be reported.
2. Enumerate a constrained library once with HEALER. Keep the original constraints and library reference throughout optimization.
   For RBFE, load `mcs-similarity` and filter that library against the actual
   reference ligand with `min_core_fraction: 0.60` (or the user's stricter cutoff)
   before choosing a batch. Use the resulting filter action as the library reference
   for all subsequent selection and scoring. Preserve candidate IDs when preparing
   OpenFE artifacts. If none pass, report the exclusions and revise enumeration
   constraints with the user; do not relax the RBFE minimum to fill a batch.
   MCS measures shared heavy atoms relative to the smaller ligand and preserves
   complete rings, matching OpenFE's gate. Tanimoto is only an optional prefilter;
   do not require it or treat a high fingerprint score as evidence of an adequate core.
   Run Boltz for the seed/reference and each selected RBFE batch using the same
   protein sequences and chain IDs, then pass completed prediction/screen action
   references to OpenFE `create_from_boltz`. Reuse the reference structure across
   batches. OpenFE extracts the components and places candidates into the
   reference frame; do not request separate aligned PDB/SDF uploads first.
3. Ask BayBE for a small initial batch with no measurements; evaluate that recommendation using the selected scoring skill's `source_action_id` input (RDKit for descriptors, Boltz for binding predictions). For RBFE, use the linked OpenFE workflow below.
4. Repeat recommendation and evaluation using cumulative measurement action references. Let validated observations inform the next batch. Preserve the user's requested round count within installed operation limits and the campaign's remaining tool budget.
5. Call the BayBE `rank` operation with all measurement action references, then cite its resulting action in `finish.evidence`. Report best values or the Pareto front, failures, exclusions, actual evaluations, constraints, and the difference between computational descriptors and experimental evidence. A prose ranking alone does not produce the structured report needed by the UI.

One to three rounds with a batch of two or three is a useful first campaign. Every HEALER call costs two operation units; each RDKit or BayBE call costs one. Loading instructions and clarifications consume model decisions. Reserve an operation for final ranking and a model decision for the report. Do not enumerate repeatedly to evade a library's fixed round limit.

If the constrained library is empty, explain that outcome and ask whether the user wants to revise constraints. If no installed tool measures a requested endpoint, state the gap and ask how to proceed. The workflow does not require a fixed sequence when the user's task only needs a subset of these capabilities.

For a named starting compound, load the available `name-to-smiles` skill and resolve the name before asking the user for SMILES. Use the exact returned structure only for a single resolved match; retain its PubChem CID and source action as evidence. Ask for clarification for ambiguous matches, unresolved names, or a salt/mixture that the next operation cannot accept. Never infer stereochemistry or strip components silently.

For binding optimization, load the available Boltz scoring contract and BayBE
before declaring the workflow unavailable. Resolve a UniProt target using the
`uniprot` skill; both Boltz backends accept sequences without receptor coordinates.
Use the configured available backend; if both are usable and no preference is
known, clarify the provider because scores and costs differ. Preserve the user's
batch size and iteration count. Enumerate once, ask BayBE for the first batch,
call Boltz `screen` with that recommendation's `source_action_id`, wait for the
runtime to collect results, then recommend the next batch using cumulative screen
references. Rank using the same objective after the requested number of rounds.
Self-hosted scoring uses `binding_affinity` MIN (log10 micromolar); Platform uses
`boltz_optimization_score` MAX (a provider ranking score, not affinity). Do not
reuse self-hosted score bounds for Platform or claim actual measured affinity.
For a single objective no normalization bounds are needed. A requested prediction
campaign authorizes these normal evaluation steps: do not ask whether to score
candidates individually when the batch operation exists. Ask only for genuinely
missing context, credentials, unavailable capabilities, or consequential choices.
Do not replace binding objectives with QED/logP. Explicit OpenFE/free-energy
requests require the appropriate OpenFE contract. Use Boltz to supply predicted
complex structures for OpenFE, then use OpenFE to calculate free energies; do not
substitute Boltz scores for binding free energies.

For adaptive RBFE, BayBE supports `openfe_relative_binding_free_energy` with
`MIN` (kcal/mol). Recommend from the similarity-filtered library, predict the
selected batch with Boltz, then call OpenFE `create_from_boltz` with the completed
Boltz actions, fixed reference, and `recommendation_action_id` for that batch.
Complete `prep`, `plan`, `submit`, and `collect` before recommending again. Feed
cumulative completed **OpenFE collect action IDs** to BayBE; Boltz scores are
only ancillary data in this workflow. For two rounds of three, the second three
are selected using the first three's RBFE values. Rank all six using those same
RBFE observations. Keep the exact reference artifact, target, repeat count,
service deployment and calculation defaults unchanged. Three repeats are the
default when unspecified. Missing or quality-failed values block the next round;
do not fabricate them or silently switch to a fixed panel. The reference is a
separate baseline, not one of the six selected analogues.

Library breadth is separate from scoring budget. Preserve requested batch size
and iterations for BayBE; do not use their product as the HEALER library cap.
When enumeration size was not specified, omit the enumeration breadth parameters
to use the deployment's HEALER defaults. A two-round, three-per-round campaign
normally explores a broader library and scores at most six recommended analogues,
plus a separately authorized or explained baseline. Pass library references to
BayBE and recommendation references to scorers so large libraries do not exceed
scorer batch limits. If too few eligible candidates remain, report the generated,
excluded and retained counts and the resulting smaller evaluation budget.
