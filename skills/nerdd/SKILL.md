---
name: nerdd
description: Predict ADMET-style properties with NERDD modules (CYP inhibition and substrate liability, sites of metabolism, promiscuity, skin sensitization, natural-product likeness) with explicit molecule identities and partial-result exclusions.
---

Use `predict` with one `module` and uniquely identified molecules (maximum 100). The
operation queues durable NERDD jobs; only the runtime's submit handler contacts the
service. Large inputs are split into several independently tracked jobs per NERDD's
batch limits. Wait for every job to resolve before using results. Do not resubmit
because a job is still running. The runtime polls every five seconds with a 900-second
job limit.

Pick the module that matches the question; run several `predict` actions for several
questions.

| module | question | properties (numbers) |
|---|---|---|
| `cyplebrity` | Does it inhibit a CYP enzyme? | `cyp1a2/2c9/2c19/2d6/3a4_inhibition` (probability 0-1), `cyp_inhibition_risk` (max of all five; omitted if any is missing) |
| `cypstrate` | Is it metabolized by a CYP enzyme? | `cyp1a2/2a6/2b6/2c8/2c9/2c19/2d6/2e1/3a4_substrate` (1 = substrate, 0 = non-substrate), `cyp_substrate_coverage`, `cyp_substrate_count` |
| `hitdexter3` | Is it a promiscuous (frequent) hitter? | six `promiscuity_*` probabilities, `promiscuity_risk` (max of all six; omitted if any is missing) |
| `np_scout` | Is it natural-product-like? | `np_likeness` (probability) |
| `skin_doctor_cp` | Skin sensitization? | `skin_sensitization_probability`, `skin_nonsensitization_probability` |
| `fame3r` | Where is it metabolized? | `som_max_probability`, `som_mean_probability`, `som_count` |
| `awesom` | Where is it metabolized (with uncertainty)? | `awesom_som_*` equivalents, `awesom_total_uncertainty` |

Use only completed job measurements and preserve property names. These are model
predictions, not experimental assay results, and not safety or toxicity conclusions.
Probabilities are the module's own scores; do not combine or compare them across
modules as if they shared a scale. Lower inhibition, promiscuity or sensitization
numbers are favorable for a drug candidate; higher `np_likeness` means more natural-
product-like, which is not by itself good or bad.

CYPstrate returns class labels, encoded as 1.0 (substrate) and 0.0 (non-substrate).
Its consensus model abstains ("No prediction") when its classifiers disagree: the
isozyme is then omitted, never replaced by zero. `cyp_substrate_coverage` counts how
many of the nine isozymes resolved, and `cyp_substrate_count` is reported only when
all nine did, so an abstention can never look like a clean molecule.

FAME3R and AweSOM predict per atom. The skill reduces each molecule to the highest and
mean atom probability and the number of atoms flagged as sites of metabolism; it does
not return per-atom detail. Missing or non-finite values are omitted, never zero.
Molecules with no usable prediction are explicit `exclusions`; a batch where every
molecule is excluded fails.

NERDD's service `nerdd` is an origin such as `https://nerdd.univie.ac.at/api`; no
credential is used. Molecule SMILES are sent to that public server: do not submit
proprietary structures to it unless the deployment points `nerdd` at a service the
organization controls. Anonymous use is quota-limited (HTTP 403 means the quota is
exhausted; retry later with fewer molecules).

Transport has no retries or redirects, a 20-second I/O timeout, a 30-second elapsed
check and a 4 MB decoded-response limit per request. Submit makes one POST. Poll reads
one status page and then bounded result pages; a result page that is not ready yet
leaves the job running for the next poll. NERDD advertises result pages indefinitely
when its entry count is unknown, so pagination is capped by the submitted molecule
count. Module parameters are fixed to the values NERDD requires (for example
NP-Scout `contour_lines=False`, FAME3R `fame_score=False`); they are not model inputs.
