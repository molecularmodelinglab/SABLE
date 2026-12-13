---
name: boltz-platform
description: Screen an owned candidate library against explicit protein sequences using Boltz Platform, preserving target-scoped scores and confidence metrics.
---

Use `screen` with a successful `candidate_library` action reference and explicit
protein sequences and unique chain IDs. Maximum 100 molecules. Service
`boltz-platform` uses the Boltz SDK and the active credential selected in the
user's Account settings. Ask the user to select Boltz Platform and an active saved
credential there if it is unavailable. Neither endpoints nor secrets belong in
model inputs. No Platform endpoint or deployment API key is required.

Keep all comparisons within the returned protein scope. `optimization_score` is a
ranking score, not affinity or binding free energy. Its range is not specified by
the SDK. Binding/structure confidence, pTM, ipTM, complex pLDDT and interface pLDDT
are documented by the installed Platform SDK as 0–1. Do not multiply or reinterpret
them as self-hosted metrics. Missing molecules are explicit exclusions. Duplicate,
ambiguous or conflicting identities fail collection. Returned structures are
retained as owned artifacts when available.
For BayBE, reference the resolved screen action even when the batch is partial.
Continue with complete objective scores; excluded candidates and molecules missing
the optimization score remain incomplete and cannot be recommended again. Report
the missing results without inventing values or resubmitting them to fill a batch.
Identity compares canonical isomeric SMILES, so equivalent atom ordering and
aromatic/Kekule notation are accepted while the original submitted SMILES and
candidate ID are retained. Changed stereochemistry, isotopes, charge, or molecular
graph remain conflicts. Without an external ID, the canonical structure must
match exactly one submitted candidate; ambiguous duplicates are rejected.

The handlers use the SDK streaming interface with automatic retries disabled and
explicitly bounded pagination. The hosted origin is fixed inside the skill so
the self-hosted service's `BOLTZ_BASE_URL` cannot redirect saved Platform keys. The package supports explicit unmodified protein sequences only;
UniProt resolution, templates, custom constraints, workspaces and modified or
cyclic proteins are outside this input contract. SMARTS filtering is disabled as
in the existing adapter so submitted candidates are not silently filtered.

Submit makes one POST. Poll makes at most one status GET and two result-page GETs.
Cancellation makes one stop POST, then at most those three GETs if completion won
the race. Provider `stopped` means cancelled; a pending/running stop response is
not confirmation. There are no retries, redirects or internal polling loops.
Each request has 20-second I/O timeout, 30-second elapsed response check and 4 MB
decoded-response limit. A failed page limit or malformed result is an error, never
a silently truncated success. Local timeout does not cancel remote work.

Jobs pin the selected credential ID and a key fingerprint when queued. Account
selection changes apply to new jobs. Deleted, inactive, foreign-owned or replaced
credentials block further provider requests; they never fall back to a deployment
key. A queued job can still be cancelled locally without its credential.

For Bayesian optimization, use `source_action_id` referencing a BayBE
recommendation (or a whole candidate library). The screen evaluates only those
selected candidates and retains the original library identity. Use its completed
action ID in BayBE's cumulative `measurement_action_ids`. `library_action_id`
remains accepted for whole-library screens; supply exactly one source reference.
Use objective `boltz_optimization_score`, mode `MAX`. Do not reuse self-hosted
affinity bounds or assume a 0–1 score range. Confidence is not the objective.
Keep exact protein sequences and chain assignments fixed across rounds. Resolve
UniProt targets through `uniprot` before asking for sequences. Model version is
not reported by this adapter; disclose that limitation.

Completed screens retain returned structure files as owned campaign artifacts when available. Each measurement includes a `structure` reference or `structure_status`. The conversation can show the corresponding molecule, 3D structure and metrics together. Missing structures do not invalidate scores and are not a reason to repeat a paid screen. Structure collection is bounded; signed download URLs are not included in results.

For OpenFE, screen the selected candidate batch and a reference library with the
same proteins, reusing existing completed structures. A single reference can be
recorded as a one-candidate library using `tanimoto-similarity.filter` with an
explicit reference `{id, smiles}` record. Pass the completed screen action IDs
to OpenFE `create_from_boltz`, including the reference molecule ID. It uses the
owned complex artifacts directly; do not ask for separate PDB/SDF uploads first.
The Platform score is not an RBFE objective; OpenFE supplies the free energies.
