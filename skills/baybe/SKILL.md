---
name: baybe
description: Recommend experimental batches and rank recorded molecular observations with explicit objectives and round limits.
---

Use `recommend` with a recorded `library_action_id` (the filtered library for RBFE), objective targets, `batch_size`, `max_rounds`, and all relevant recorded `measurement_action_ids`. Start with an empty measurement list for an initial design. Never supply invented measurement values or copy values from prose: the runtime resolves recorded observations by reference, enforcing identity, method, units and completeness.

Both `batch_size` and `max_rounds` support values from 1 to 100. Recommendation and ranking inputs accept up to 100 cumulative measurement references. Campaign action/unit budgets and available library candidates still constrain execution.

Evaluate the returned recommendation by calling the objective-appropriate scoring operation with `source_action_id` equal to the recommendation action ID. Each previously recommended candidate must have recorded observations or an explicit terminal exclusion before another batch is requested. Continue after partial batches using only complete objective rows for training; report incomplete IDs and keep them out of subsequent recommendations. Do not invent missing scores or resubmit failed candidates to fill a batch. Unresolved jobs still require waiting or reconciliation. Keep cumulative measurement references; leaving out earlier batches is rejected. Stop when `stop_reason` is present, the library is exhausted, or the chosen round limit is reached. The final batch may be smaller than the requested size.

The search space is a discrete set of ligands, represented by one `SubstanceParameter`
mapping compound IDs to SMILES and encoded with Mordred molecular descriptors by
default. The optional `encoding` on `recommend` can explicitly select `ECFP` or
`RDKITFINGERPRINT`. Later rounds inherit the first round's encoding; changing it
within an optimization is rejected. Scores
are objective targets, not additional controllable parameters. BayBE recommends
existing ligand IDs from this library; optimization itself does not enumerate molecules.

Default to `single` for one objective and `pareto` for multiple objectives. Omitting
`strategy` applies this default on the first recommendation; later recommendations
and ranking inherit the recorded strategy. Pareto keeps the objectives separate
and searches for trade-offs; it does not require objective weights or normalization
bounds for MAX/MIN targets. Do not choose a weighted compromise unless requested.
Use `desirability` only when explicitly selected, with increasing normalization
bounds and positive weights. `MATCH` requires bounds and targets their midpoint.
Desirability bounds normalize each objective before combining; they are not hard
feasibility constraints. Objectives, strategy and maximum rounds are fixed after
the first recommendation for a library. Do not silently change the optimization problem.

Use `rank` on the same library and cumulative measurement references for the final report. It uses SABLE's existing ranking implementation and reports only measured candidates. Cite the ranking action and relevant measurement actions; do not describe a recommendation as an observed improvement. Comparisons to the starting molecule require a separately recorded baseline measurement. RDKit-derived objectives do not establish potency, safety, or experimental hit-to-lead success.

The local implementation is declared in `manifest.json` and runs through `worker.py`; deployment requirements are checked before this capability is advertised.

Target-specific predictions are also supported. For self-hosted Boltz use
`binding_affinity` with `MIN`; for Boltz Platform use `boltz_optimization_score`
with `MAX`. These are different metrics and must not be substituted for one
another or merged into a common affinity value. Do not assume bounds for Platform
scores. Use `single` without normalization bounds for a single score objective.
Evaluate each recommendation with the available Boltz skill's `screen`, passing
its action ID as `source_action_id` and the same explicit proteins each time.
Pass completed screen action IDs to subsequent recommendation/ranking operations.
The runtime resolves native provider outputs into observations, validates molecule
and library identity, and rejects mixed targets and incompatible provenance.
Both backends support batches; self-hosted batches consist of independently
tracked molecule jobs. Missing scores prevent advancing to the next round; report
failures instead of treating confidence or a descriptor as an affinity score.

For adaptive RBFE, use `openfe_relative_binding_free_energy` with `MIN`, in
kcal/mol. More negative means more favorable binding relative to the fixed
reference. BayBE selects candidates; OpenFE evaluates them and its collected
values train the next BayBE round. Boltz supplies structures for this workflow.
Its prediction scores do not satisfy the RBFE objective.

Enumerate once and apply `mcs-similarity.filter` against the reference with
`min_core_fraction: 0.60` before requesting any RBFE recommendation. Use its
retained library throughout optimization. Tanimoto is optional and does not
establish shared-core coverage. For each batch:

1. Call `recommend` on the filtered library. For two rounds of three, set
   `batch_size: 3`, `max_rounds: 2`, `strategy: single`, and the RBFE target above.
2. Run the selected Boltz backend for that recommendation and, once, the separate
   reference. Reuse its exact structure artifact in every round.
3. Call OpenFE `create_from_boltz` with `protocol: rbfe`, completed Boltz
   `source_action_ids`, the reference ID, and `recommendation_action_id` set to
   this BayBE recommendation. Select exactly that batch plus the reference.
4. Complete OpenFE `prep`, `plan`, `submit`, and `collect`. Pass the completed
   **collect action ID** in cumulative `measurement_action_ids` to the next
   recommendation. Wait for every previously selected candidate's valid RBFE
   value before advancing. After the final round, call `rank` with all collections.

Keep the library, protein target, reference ID/chemistry/structure, service,
repeat count, and calculation settings fixed. The binding records these exposed
settings and rejects mixed scopes. The service does not report its version or
full default physical settings: keep that deployment and its defaults stable.
The reference's zero is a baseline, not an extra evaluated analogue. Training
uses scalar reference-relative means; reported network-fit uncertainties are
not uncertainties of the reference difference. Missing, disconnected, or
quality-failed results never become zero-valued training observations. Flagged
collections cannot train the optimizer even when collection was explicitly
allowed. Only linked RBFE collections support this objective; standalone
uploads, ABFE, and SepTop are not adaptive objectives in this skill.
