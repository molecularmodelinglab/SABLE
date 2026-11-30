---
name: boltz-selectivity
description: Compare self-hosted Boltz-2 predictions for one ligand across two receptors, or score a recorded BayBE recommendation for target potency and selectivity.
---

Identify the desired target and the off-target. Resolve both to explicit sequences and chain assignments using the existing Boltz conventions. Confirm that they describe biologically distinct receptors. Keep the same receptor definitions and deployment throughout the campaign.

For each ligand, submit two standard `boltz.predict` operations. Supply the same molecule ID and SMILES to both. Set `proteins` to the chains of the desired target for one request and to the chains of the off-target for the second request. Keep the recorded action ID for each role. The jobs can be queued independently. The deployment controls how many run concurrently. Reuse existing successful actions for matching ligand and receptor inputs. A pending receipt or failed job does not supply an affinity.

For one ligand, call `compare` with `target_action_id` and `off_target_action_id`. Report both native log10 micromolar scores and their signed difference, off-target minus target. A positive difference of one corresponds to a tenfold predicted concentration ratio favoring the target. Comparisons between proteins are model estimates, especially when one protein may be a nonbinder.

For optimization, ask BayBE to minimize `binding_affinity` on the target and maximize `boltz_selectivity_log10` with the Pareto strategy. For every candidate in the recorded recommendation, submit or reuse both single-receptor predictions. Call `collect` once with `source_action_id` set to the recommendation action ID and `pairs` containing one pair of named prediction action IDs per candidate. A recorded candidate library can also be used as the source. Pair order may differ from recommendation order. The first completed batch establishes receptor roles for that library.

Pass cumulative **collect action IDs** to BayBE's `measurement_action_ids` for recommendation and ranking. For N candidates each round needs 2N prediction actions plus one collection and one recommendation. Size batches and rounds to the available campaign action budget. Report missing or failed predictions before advancing.
