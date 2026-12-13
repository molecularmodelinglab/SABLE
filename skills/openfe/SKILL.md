---
name: openfe
description: Run OpenFE free energies from recorded Boltz complex structures or owned coordinate uploads, with explicit preparation and execution phases.
---

Use the configured `openfe` origin and optional service credential reference.
The normal route from SMILES is **Boltz structure prediction, then OpenFE**.
Load the available Boltz skill and reuse suitable completed predictions first.
If bound structures are absent, resolve the target sequence through `uniprot`
when needed and run Boltz for the seed/reference and the selected candidate batch,
using the same protein sequences and chain assignments (for example, QPRT as
chain A). Wait for completed results with retained `structure` artifacts.
Do not ask for a receptor PDB and aligned ligand SDF uploads before checking this
route, and do not claim that the installed workflow cannot generate poses.

For self-hosted Boltz, use `predict` for the reference and `screen` for a recorded
candidate batch. For Platform, `screen` the batch; obtain a separate reference
screen using a one-candidate library (the `mcs-similarity.filter` operation
can create that library from an explicit `{id, smiles}` reference record).
Only predict the requested batch plus a reusable reference, not the whole
filtered library by default. Preserve candidate IDs. A requested OpenFE workflow
includes its necessary Boltz structure preparation; respect the selected provider
and available budget.

Call `create_from_boltz` with completed `source_action_ids`, protocol, and the
reference ID for RBFE/SepTop. Optionally select `candidate_ids` from those actions;
include the reference. For example:

```json
{"protocol": "rbfe", "source_action_ids": ["reference-prediction", "batch-1-predictions"], "reference": "seed", "candidate_ids": ["seed", "mol-a", "mol-b", "mol-c"], "recommendation_action_id": "recommend-1"}
```

The operation reads owned PDB/mmCIF complex artifacts directly, retains provenance,
and selects their protein chains and single ligand. It rejects incomplete results,
missing structures, mixed target scopes, ambiguous components, and mismatched
ligand atom inventories. OpenFE preparation extracts components, assigns chemistry
from the recorded SMILES, and validates the pose. For RBFE/SepTop, the reference
complex defines the protein and bound coordinate frame; non-reference ligands use
OpenFE's `mcs` pose placement into that frame. Independently predicted complexes
are not assumed to be pre-aligned. ABFE keeps each complex's own frame.

Use three repeats when the user has not specified a count (the
`create_from_boltz` default); preserve an explicit count within 1–20. Boltz scores
are not free energies and must not replace OpenFE's requested objective.
Both creation operations send `execution.profile` from the deployment's
`OPENFE_EXECUTION_PROFILE` (for example, `local_multi`), falling back to the
explicit name `local` only when unset or blank. The profile name must be defined
on the OpenFE server. Do not ask the user to repeat an already configured profile
or supply backend/GPU settings as model arguments. Its definition remains on the
server. The chosen name is captured before queueing and retained through prep,
plan, submit and collection; later environment changes cannot alter a queued job.
Already-created provider campaigns keep their stored profile. A running campaign
cannot be switched by editing its manifest or changing SABLE's environment.
BayBE supports adaptive RBFE through `openfe_relative_binding_free_energy` in
`MIN` mode. For this workflow, set `recommendation_action_id` to the recorded
BayBE batch; the selected ligands must exactly match that recommendation plus a
separate reference. Omit that input for a standalone OpenFE panel. Only RBFE via
this linked Boltz route supports adaptive feedback. Preserve requested adaptive
rounds; do not replace them with a fixed panel or Boltz-score optimization.

The linked workflow retains library/candidate identity and calculation scope
through every phase. Reuse the exact reference artifact and keep protein target,
reference chemistry/ID, service, execution profile, repeats, and settings fixed across batches.
The service's full defaults and version are not reported, so keep the deployment
and its defaults stable too. After collection, give the completed collect action
ID to BayBE as a measurement reference. Its validated reference-relative means
train the next recommendation; the reference itself is excluded from training.
Use cumulative collection references for subsequent recommendations and ranking.

`create` remains available for user-provided aligned `protein_artifact_id` (PDB)
and ligand `artifact_id` (SDF) inputs. Request replacement coordinates only when
Boltz is unavailable, a completed result lacks a usable structure, or automatic
selection cannot resolve the complex. Inspect `structure_status` and explain the
specific missing item; do not automatically repeat a paid prediction. Never ask
the model to reconstruct coordinates. Both creation operations derive provider
campaign names from the owned campaign/action. Supply unique ligand IDs and an
explicit reference from the same selected set for network protocols.

For **RBFE**, load `mcs-similarity` and filter the enumerated library against
the explicit reference before BayBE selection or Boltz coordinate preparation.
Require **MCS core coverage >= 0.60**, calculated as shared heavy atoms divided
by the smaller molecule's heavy-atom count. Match ring atoms to ring atoms and
retain complete rings. Tanimoto is optional; a fingerprint score above 0.70 can
still fail OpenFE's 0.60 common-core gate. Use the filter action's candidate IDs
and the same reference throughout. Both creation operations recheck every pair
and reject the entire request before queueing if any candidate fails or its MCS
search times out. The request explicitly sets `similarity.min_core_fraction: 0.60`
and `similarity.allow_ring_break: false` on the service. No ligands are silently
removed. A higher minimum is stricter; a provider message saying to raise it to
keep a rejected compound has the direction backwards. Passing this gate does
not replace atom-mapping, charge, stereochemical, pose or simulation quality
checks. ABFE and SepTop do not apply this RBFE cutoff.

For the separate PDB/SDF `create` route, coordinates must already be in one bound
coordinate frame. Each SDF represents
one ligand, and the PDB represents the intended protein without unresolved extra
components. Before queueing, RDKit requires exactly one readable molecule, finite
3D coordinates, and canonical graph/ stereochemistry agreement with the declared
SMILES after removing explicit hydrogens. PDB input must contain ATOM or HETATM
records; full protein format validation is delegated to the service. These checks
cannot establish that a pose is correctly bound or aligned. Boltz prediction and
OpenFE preparation provide the automatic pose route described above. Neither
route silently chooses ligand protonation states or resolves ambiguous cofactors
or multi-ligand files. Upload is limited to 32 ligands (including the reference)
and 3 MB total coordinate text. These are a narrow subset of the hosted API:
advanced settings, cofactor specifications, relaxation controls, custom selectors, custom
networks and per-operation profile overrides are unsupported. The deployment
selects the execution profile as described above. Separate PDB/SDF network input preserves supplied poses
(`keep`); Boltz complex input uses `mcs` for candidates. Both use a radial reference
network; ABFE disables ligand neutralization.

After create finishes, call `advance` with the previous completed action ID and
`stage: prep`, then `plan`, then `submit`. Each is a new durable job with one POST;
its poll observes only GET campaign status. Phase completion means that phase
finished, not that free energies are ready (Slurm submission may only queue work).
Do not branch or run concurrent phases against one campaign.

Then call `collect` with the completed submit action ID. Submission validates the
owned campaign and returns its ID without gathering. Automatic polling gathers
through GET `/results` or `/network` until all runs finish; incomplete runs remain
`running`, with no scientific result and no new model action required. The reference
API's `gather_campaign` deterministically writes result tables and marks completed
runs done without launching computation. This is an explicit, repeat-safe result
materialization exception to read-only polling. No poll starts prep, plan, or
simulation submission. Create, stage and collection jobs can be reconciled to their
derived campaign IDs. No provider
cancellation API exists. A local wait deadline does not stop submitted computation.

ABFE values are absolute binding free energies in kcal/mol. RBFE and SepTop values
are fitted network means rebased to the explicit reference, also kcal/mol; neither
is absolute binding free energy. Their reported uncertainty belongs to the network
mean fit, **not** the reference difference (covariance is unavailable). Preserve
protocol, edge direction, reference, native fit values, uncertainty and exclusions.
Reject incomplete repeats, invalid numbers, duplicate identities and failed edges
that contributed partial estimates to a fit. Missing/disconnected ligands produce
partial results only when a valid reference and candidate remain.

Failed quality checks are rejected with structured diagnostics by default. An
explicit `allow_failed_quality: true` permits flagged values and retains warnings;
it never bypasses execution/repeat/numeric/identity validation.
Flagged collections remain ineligible for adaptive BayBE training. Partial
collections preserve valid values for the next BayBE round. Missing/disconnected
candidates remain incomplete and are excluded from subsequent recommendations;
only candidates with complete objective values train the optimizer.

Request bounds: create one POST; advance one status GET plus one POST; stage/create
poll one status GET; collect submit one status GET; collect poll at most three GETs.
No HTTP retries or redirects.
Each request has 20-second I/O timeout, 30-second elapsed response check and 4 MB
decoded-response limit. The handlers adapt scientific checks from
`tools/openfe_tool.py` without invoking its blocking wait wrappers.
