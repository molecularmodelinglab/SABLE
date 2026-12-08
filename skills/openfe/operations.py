"""Queue explicitly sequenced OpenFE phases using owned result references."""
import hashlib
import io
import math
import os
import re
from collections import Counter

from rdkit import Chem

from sable_runtime.common_core import RBFE_MIN_CORE_FRACTION, score_candidates
from sable_runtime.science import canonical


def _execution_profile():
    # Capture deployment configuration before queueing; workers must replay it.
    return os.environ.get('OPENFE_EXECUTION_PROFILE', '').strip() or 'local'


def _validate_ligand(text, smiles):
    supplier = Chem.ForwardSDMolSupplier(io.BytesIO(text.encode()), removeHs=False)
    molecules = list(supplier)
    if len(molecules) != 1 or molecules[0] is None:
        raise ValueError('Each ligand SDF must contain exactly one readable molecule')
    molecule = molecules[0]
    declared = Chem.MolFromSmiles(smiles)
    if declared is None or not declared.GetNumAtoms():
        raise ValueError('Invalid declared ligand SMILES')
    graph = lambda mol: Chem.MolToSmiles(Chem.RemoveHs(mol), canonical=True, isomericSmiles=True)
    if graph(molecule) != graph(declared):
        raise ValueError('Ligand SDF graph or stereochemistry does not match its declared SMILES')
    if molecule.GetNumConformers() != 1 or not molecule.GetConformer().Is3D():
        raise ValueError('Ligand SDF must contain a three-dimensional conformer')
    coordinates = molecule.GetConformer().GetPositions()
    if any(not math.isfinite(float(value)) for point in coordinates for value in point):
        raise ValueError('Ligand SDF coordinates must be finite')
    if molecule.GetNumAtoms() > 1 and len({tuple(point) for point in coordinates}) < 2:
        raise ValueError('Ligand SDF has no usable conformer coordinates')


def _validate_ligands(inputs):
    ligands = [row['id'] for row in inputs['ligands']]
    if (not 1 <= len(ligands) <= 32 or len(set(ligands)) != len(ligands)
            or any(not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}', name) for name in ligands)):
        raise ValueError('Provide one to 32 unique, valid ligand IDs')
    if inputs['protocol'] in {'rbfe', 'septop'}:
        if inputs.get('reference') not in ligands or len(ligands) < 2:
            raise ValueError('Network calculations require a reference and at least one candidate')
    elif 'reference' in inputs:
        raise ValueError('ABFE is absolute and does not accept a reference offset')
    if inputs['protocol'] == 'rbfe':
        reference = next(row for row in inputs['ligands'] if row['id'] == inputs['reference'])
        candidates = [row for row in inputs['ligands'] if row['id'] != inputs['reference']]
        similarity = score_candidates(reference['smiles'], candidates)
        if similarity['exclusions']:
            excluded = ', '.join(row['candidate_id'] for row in similarity['exclusions'])
            raise ValueError(
                f'RBFE requires candidate-reference MCS core coverage >= {RBFE_MIN_CORE_FRACTION:.2f} '
                f'without breaking rings; ineligible or unassessed candidates: {excluded}. '
                'Use mcs-similarity.filter before selecting candidates or generating poses.'
            )
        return similarity['similarity']
    return None


def create(inputs, context):
    similarity = _validate_ligands(inputs)
    payload = dict(inputs)
    payload['execution_profile'] = _execution_profile()
    if similarity is not None:
        payload['similarity_filter'] = similarity
    payload.pop('protein_artifact_id')
    payload['protein_pdb'] = context.read_artifact(inputs['protein_artifact_id'])
    payload['ligands'] = [{'id': row['id'], 'smiles': row['smiles'],
                           'sdf': context.read_artifact(row['artifact_id'])} for row in inputs['ligands']]
    coordinates = [payload['protein_pdb'], *(row['sdf'] for row in payload['ligands'])]
    if any(not isinstance(text, str) or not text.strip() for text in coordinates):
        raise ValueError('OpenFE requires nonempty owned coordinate artifacts')
    if sum(len(text.encode()) for text in coordinates) > 3_000_000:
        raise ValueError('OpenFE coordinate upload exceeds package limit')
    if not any(line.startswith(('ATOM  ', 'HETATM')) for line in payload['protein_pdb'].splitlines()):
        raise ValueError('Protein PDB must contain ATOM or HETATM records')
    for ligand in payload['ligands']:
        _validate_ligand(ligand['sdf'], ligand['smiles'])
    payload['origin_action_id'] = context.action_id
    payload['campaign_name'] = _name(context.campaign_id, context.action_id)
    return context.submit_job('create', payload)


def _boltz_measurements(result):
    if not result:
        raise ValueError('Use completed Boltz prediction or screen action IDs from this campaign')
    if result.get('kind') == 'remote_batch_result':
        return [row for child in result['results'] for row in _boltz_measurements(child)]
    if result.get('kind') == 'boltz_prediction' and result.get('provider') == 'self_hosted':
        rows = [result['measurement']]
    elif result.get('kind') == 'boltz_screen' and result.get('provider') == 'platform':
        rows = result['measurements']
    else:
        raise ValueError('Use completed Boltz prediction or screen action IDs from this campaign')
    scope = result.get('protein_scope_id')
    if not isinstance(scope, str) or not scope.startswith('boltz-target:'):
        raise ValueError('Boltz structures must retain their protein target scope')
    return [(row, scope, result['provider']) for row in rows]


def _inspect_complex(content, smiles):
    """Select an unambiguous bound complex; OpenFE prep assigns chemistry and aligns poses."""
    import gemmi

    try:
        if '_atom_site.' in content and 'data_' in content:
            structure = gemmi.make_structure_from_block(gemmi.cif.read_string(content).sole_block())
            file_format = 'cif'
        else:
            structure = gemmi.read_pdb_string(content)
            structure.setup_entities()
            file_format = 'pdb'
    except Exception:
        raise ValueError('Boltz artifact is not a readable PDB/mmCIF complex') from None
    if len(structure) != 1:
        raise ValueError('Boltz inputs require exactly one structure model')
    proteins, ligands = {}, []
    for chain in structure[0]:
        for residue in chain:
            if not len(residue):
                raise ValueError('Boltz complex contains an empty residue')
            for atom in residue:
                if atom.altloc not in {'\x00', ' '}:
                    raise ValueError('Boltz complex has unresolved alternate atom locations')
                if not all(math.isfinite(value) for value in (atom.pos.x, atom.pos.y, atom.pos.z)):
                    raise ValueError('Boltz complex coordinates must be finite')
            if residue.entity_type == gemmi.EntityType.Polymer:
                if not gemmi.find_tabulated_residue(residue.name).is_amino_acid():
                    raise ValueError('Automatic Boltz inputs support protein polymers only')
                proteins.setdefault(chain.name, []).append(residue.name)
            elif residue.entity_type == gemmi.EntityType.NonPolymer:
                ligands.append((chain.name, residue))
            elif residue.entity_type != gemmi.EntityType.Water:
                raise ValueError('Boltz complex contains unclassified residues')
    if not proteins or len(ligands) != 1:
        raise ValueError('Boltz inputs require protein chains and exactly one ligand residue; resolve cofactors or ambiguous components explicitly')
    ligand_chain, residue = ligands[0]
    if ligand_chain in proteins:
        raise ValueError('Protein and ligand must occupy distinct chains')
    if len({atom.name for atom in residue}) != len(residue):
        raise ValueError('Boltz ligand contains duplicate atom names')
    molecule = Chem.MolFromSmiles(canonical(smiles))
    expected = Counter(atom.GetSymbol() for atom in molecule.GetAtoms() if atom.GetAtomicNum() != 1)
    observed = Counter(atom.element.name for atom in residue if not atom.element.is_hydrogen)
    if observed != expected:
        raise ValueError('Boltz ligand atoms do not match the recorded SMILES')
    if len(residue) > 1 and len({(atom.pos.x, atom.pos.y, atom.pos.z) for atom in residue}) < 2:
        raise ValueError('Boltz ligand has no usable pose coordinates')
    return {'format': file_format, 'protein_chains': sorted(proteins),
            'selector': {'chain': ligand_chain, 'resname': residue.name, 'resid': residue.seqid.num}}, proteins


def create_from_boltz(inputs, context):
    """Resolve owned Boltz structures and queue a combined-structure OpenFE request."""
    recorded = {}
    for action_id in inputs['source_action_ids']:
        for row, scope, provider in _boltz_measurements(context.results.get(action_id)):
            if row['id'] in recorded:
                raise ValueError('Ambiguous repeated molecule ID in Boltz source actions')
            recorded[row['id']] = (row, scope, provider, action_id)
    selected = inputs.get('candidate_ids', list(recorded))
    if not selected or not set(selected) <= recorded.keys():
        raise ValueError('Select completed Boltz molecule IDs, including the reference for a network')
    ligands = [{'id': identity, 'smiles': recorded[identity][0]['smiles']} for identity in selected]
    payload = {'protocol': inputs['protocol'], 'ligands': ligands, 'repeats': inputs.get('repeats', 3),
               'execution_profile': _execution_profile()}
    if 'reference' in inputs:
        payload['reference'] = inputs['reference']
    similarity = _validate_ligands(payload)
    scopes = {recorded[identity][1] for identity in selected}
    if len(scopes) != 1:
        raise ValueError('All Boltz structures must use the same protein sequences and chain assignments')
    if similarity is not None:
        payload['similarity_filter'] = similarity
    payload.update(coordinate_source='boltz', structure_sources=[], protein_scope_id=scopes.pop())
    total_bytes, target = 0, None
    for ligand in ligands:
        row, scope, provider, action_id = recorded[ligand['id']]
        artifact = row.get('structure')
        if not isinstance(artifact, dict) or not artifact.get('id'):
            raise ValueError(f"Boltz returned no retained structure for {ligand['id']}; inspect structure_status before retrying or requesting replacement coordinates")
        content = context.read_artifact(artifact['id'])
        if not isinstance(content, str) or not content.strip():
            raise ValueError('Boltz complex artifact must contain coordinate text')
        total_bytes += len(content.encode())
        if total_bytes > 3_000_000:
            raise ValueError('OpenFE coordinate upload exceeds package limit; select a smaller batch')
        selection, proteins = _inspect_complex(content, ligand['smiles'])
        if target is not None and proteins != target:
            raise ValueError('Boltz complexes contain different protein chains or residue sequences')
        target = proteins
        ligand.update(selection, structure_text=content)
        payload['structure_sources'].append({'candidate_id': ligand['id'], 'action_id': action_id,
            'artifact_id': artifact['id'], 'provider': provider})
    if 'recommendation_action_id' in inputs:
        from sable_runtime.free_energy import bind_recommendation
        payload['optimization_context'] = bind_recommendation(
            context.results, inputs['recommendation_action_id'], payload, context.service.endpoint)
    payload['origin_action_id'] = context.action_id
    payload['campaign_name'] = _name(context.campaign_id, context.action_id)
    return context.submit_job('create', payload)


def _name(campaign_id, action_id):
    return 'sable_' + hashlib.sha256((campaign_id + ':' + action_id).encode()).hexdigest()[:32]


def _previous(inputs, context):
    previous = context.results.get(inputs['previous_action_id'])
    if not previous or previous.get('kind') != 'openfe_campaign':
        raise ValueError('An owned OpenFE campaign result is required')
    if previous['campaign_name'] != _name(context.campaign_id, previous['origin_action_id']):
        raise ValueError('OpenFE campaign does not belong to this campaign')
    payload = {key: previous[key] for key in (
        'campaign_name', 'origin_action_id', 'protocol', 'ligands', 'reference', 'repeats', 'stage')}
    for key in ('execution_profile', 'optimization_context'):
        if key in previous:
            payload[key] = previous[key]
    return payload


def advance(inputs, context):
    payload = _previous(inputs, context)
    expected = {'prep': 'created', 'plan': 'prep', 'submit': 'plan'}[inputs['stage']]
    if payload['stage'] != expected:
        raise ValueError('OpenFE phases must follow create, prep, plan, submit')
    payload['stage'] = inputs['stage']
    return context.submit_job('stage', payload)


def collect(inputs, context):
    payload = _previous(inputs, context)
    if payload['stage'] != 'submit':
        raise ValueError('OpenFE collection requires a completed submit phase')
    payload['allow_failed_quality'] = inputs.get('allow_failed_quality', False)
    return context.submit_job('collect', payload)
