---
name: healer-api
description: Enumerate reaction-based analogues through the remote HEALER API with durable jobs and explicit scaffold and descriptor constraints.
---

Use `enumerate` with explicit starting SMILES to submit a remote enumeration. The returned `remote_job` is a receipt, not a candidate library. Wait for the runtime to resolve the job before using its candidate-library result with downstream skills. Do not resubmit simply because a job is running. The runtime polls every five seconds with a 900-second job limit.

Set `scaffold_smarts` to preserve a substructure and `property_filters` for hard descriptor bounds. The scaffold must occur in the starting molecule; ask for clarification when the protected scaffold is ambiguous. Results use the same canonicalization, identity, starting-molecule exclusion, deduplication, and constraint filtering as the local HEALER library. `max_total_products` caps raw products before filtering, so the final library may be smaller or empty. Do not silently relax constraints.

The deployment selects the default mode in `config/healer.yml` (MoleculeHEALER by default). SiteHEALER requires explicit zero-based RDKit atom indices for the supplied SMILES in `reactive_sites`; do not guess numbering. FragmentHEALER uses the molecule route with `use_fragment_healer: true`. The molecule route accepts `seed` as `random_seed`; SiteHEALER and FragmentHEALER do not use molecule decomposition seeds. Do not claim deterministic seed replay just because a seed was sent. Cancellation is not exposed by this package. A server-revoked job is reported as cancelled.

The deployment supplies the `healer-api` service endpoint and optional bearer credential. Stock and shared enumeration defaults come from `config/healer.yml`. This package needs RDKit and requests, but no local HEALER installation or building-block data. The API contract and status translation are implemented in `remote.py`; the manifest declares the durable job and schemas.

Retained reaction rows, API statistics, and actual remote job identity provide computational provenance, not evidence of experimental synthesis, commercial availability, or biological activity.

Keep library generation separate from downstream evaluation batch size and rounds.
Use `max_total_products` for the raw product cap. A user asking for two rounds of three predictions has
not requested a six-molecule library. Unless the user specifies enumeration
breadth, omit `max_total_products`, `n_compositions` and `max_bbs_per_frag`: the
host resolves them from `config/healer.yml`, including the product ceiling.
The same file supplies `max_evals_per_comp`, `max_products_per_comp`,
`shuffle_bb_order`, `sim_threshold`, `seed`, `randomize_compositions`,
`retro_tree_depth`, `min_frag_size`, `site_rules` and `site_struct_rules`.
Each can be overridden explicitly by operation inputs where the mode supports it.
Use `custom_sites` for explicit cut bonds in the original input atom order;
it is specific to the submitted structure and has no deployment default.
`max_bbs_per_frag` of 0 or -1 selects by similarity threshold instead of a fixed
building-block count. `seed: -1` requests no fixed seed.

Molecule mode sends seed and decomposition settings. Fragment mode sends
`use_fragment_healer: true` plus building-block selection and enumeration caps.
Site mode sends `site_rules` as `rules`, `site_struct_rules` as `struct_rules`,
reactive indices and enumeration caps. Explicit settings that do not apply to the
selected mode are rejected rather than silently dropped.

The exact submitted body is recorded as `provenance.requested_parameters`.
`seed_sent` records whether `random_seed` was included. The server may clamp
requests to its deployment limits, and its response does not report effective
settings. Therefore `effective_parameters` is null; `seed_applied` is unconfirmed
(null) when a fixed seed was sent, or false when no fixed seed applies. Do not
claim that requested limits were necessarily the limits used by the server.
Compositions describe search breadth, not molecule count. Molecule enumeration
receives breadth settings as `max_total_products`, `n_compositions` and
`max_bbs_per_frag`; the site route does not accept composition/fragment breadth.

Generate the library once and let BayBE select evaluation batches by action
reference. Score the recommendation, not the entire library. Report the returned
`enumeration` counts: source rows, retained rows, exclusions by reason, any
truncation, and eligible analogues. A raw cap is not a guaranteed usable yield;
never remove user constraints to inflate it. The API's complete result response
is bounded to 32 MB; oversize responses fail explicitly rather than producing a
silently partial library. Provider-side exclusions not present in `complete`
cannot be inferred; provider statistics remain available in provenance.
