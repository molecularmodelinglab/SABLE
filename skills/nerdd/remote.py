"""Bounded access to NERDD's job-based prediction API.

NERDD (https://nerdd.univie.ac.at) hosts QSAR modules behind one REST API. A job is
submitted for a batch of molecules, polled until complete, and its results are then
read page by page. Each runtime invocation makes bounded, non-retrying requests: the
runtime owns scheduling, so waiting never happens inside a handler.

Module result fields follow each module's ``nerdd.yml`` configuration
(https://github.com/molinfo-vienna). Raw outputs are reduced to plain per-molecule
numbers; absent or abstained predictions are omitted, never replaced by zero.
"""
import json
import math
import re
import time

import httpx
from sable_runtime.diagnostics import DiagnosticError, failed_job, http_error


MAX_RESPONSE_BYTES = 4_000_000
REQUEST_DEADLINE_SECONDS = 30
POLL_DEADLINE_SECONDS = 120
MAX_ROWS = 10_000
REJECTED_STATUSES = {400, 401, 403, 404, 405, 413, 415, 422, 429}

SUBSTRATE_ISOZYMES = {
    'prediction_1a2': 'cyp1a2_substrate', 'prediction_2a6': 'cyp2a6_substrate',
    'prediction_2b6': 'cyp2b6_substrate', 'prediction_2c8': 'cyp2c8_substrate',
    'prediction_2c9': 'cyp2c9_substrate', 'prediction_2c19': 'cyp2c19_substrate',
    'prediction_2d6': 'cyp2d6_substrate', 'prediction_2e1': 'cyp2e1_substrate',
    'prediction_3a4': 'cyp3a4_substrate',
}
INHIBITION = {
    'prediction_1': 'cyp1a2_inhibition', 'prediction_2': 'cyp2c9_inhibition',
    'prediction_3': 'cyp2c19_inhibition', 'prediction_4': 'cyp2d6_inhibition',
    'prediction_5': 'cyp3a4_inhibition',
}
PROMISCUITY = {
    'prediction_1': 'promiscuity_target_based', 'prediction_2': 'promiscuity_target_based_high',
    'prediction_3': 'promiscuity_cell_based', 'prediction_4': 'promiscuity_cell_based_high',
    'prediction_5': 'promiscuity_cell_based_extended',
    'prediction_6': 'promiscuity_cell_based_extended_high',
}

# ``api_id`` is NERDD's own module id when it differs from the SABLE id. ``params``
# are required by NERDD: jobs that leave its boolean parameters unset are rejected.
MODULES = {
    'cypstrate': {
        'api_id': 'cypstrate', 'level': 'molecule', 'batch_size': 50,
        'params': {'prediction_mode': 'best_performance'},
        'properties': (*SUBSTRATE_ISOZYMES.values(), 'cyp_substrate_count', 'cyp_substrate_coverage'),
    },
    'cyplebrity': {
        'api_id': 'cyplebrity', 'level': 'molecule', 'batch_size': 50, 'params': {},
        'properties': (*INHIBITION.values(), 'cyp_inhibition_risk'),
    },
    'hitdexter3': {
        'api_id': 'hitdexter3', 'level': 'molecule', 'batch_size': 50, 'params': {},
        'properties': (*PROMISCUITY.values(), 'promiscuity_risk'),
    },
    'np_scout': {
        'api_id': 'np-scout', 'level': 'molecule', 'batch_size': 50,
        'params': {'contour_lines': False, 'quality': 'low'},
        'properties': ('np_likeness',),
    },
    'skin_doctor_cp': {
        'api_id': 'skin-doctor-cp', 'level': 'molecule', 'batch_size': 25, 'params': {},
        'properties': ('skin_sensitization_probability', 'skin_nonsensitization_probability'),
    },
    'fame3r': {
        'api_id': 'fame3r', 'level': 'atom', 'batch_size': 10,
        'params': {'metabolism_subset': 'all', 'fame_score': False, 'shannon_entropy': False},
        'properties': ('som_max_probability', 'som_mean_probability', 'som_count'),
    },
    'awesom': {
        'api_id': 'awesom', 'level': 'atom', 'batch_size': 10, 'params': {},
        'properties': ('awesom_som_max_probability', 'awesom_som_mean_probability',
                       'awesom_som_count', 'awesom_total_uncertainty'),
    },
}


def _number(value):
    """Return a finite float, or None for nulls, strings that are not numbers, and NaN."""
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float, str)):
        try:
            number = float(value.strip() if isinstance(value, str) else value)
        except (ValueError, OverflowError):  # not numeric, or an integer too large for a float
            return None
        return number if math.isfinite(number) else None
    return None


def _flag(value):
    """Parse a provider boolean. Anything ambiguous is missing, not truthy."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    if isinstance(value, str) and value.strip().lower() in {'true', 'false', '1', '0'}:
        return value.strip().lower() in {'true', '1'}
    return None


def _mapped(row, fields):
    values = {}
    for source, name in fields.items():
        number = _number(row.get(source))
        if number is not None:
            values[name] = number
    return values


def _substrate_label(value):
    """Encode a CYPstrate label. An abstention ("No prediction") is missing, not 0.0."""
    label = str(value or '').strip().lower().replace('_', '-').replace(' ', '-')
    if label.startswith('non-substrate'):
        return 0.0
    if label.startswith('substrate'):
        return 1.0
    return None


def _cypstrate(rows):
    row = rows[0]
    values = {}
    for source, name in SUBSTRATE_ISOZYMES.items():
        encoded = _substrate_label(row.get(source))
        if encoded is not None:
            values[name] = encoded
    resolved = [values[name] for name in SUBSTRATE_ISOZYMES.values() if name in values]
    if not resolved:
        return {}  # Nothing resolved: an explicit exclusion, not a measurement.
    values['cyp_substrate_coverage'] = float(len(resolved))
    # The consensus model abstains when its classifiers disagree. Summing only the
    # resolved isozymes would make an uncertain molecule look clean, so the count is
    # reported only when every isozyme resolved; coverage always says how many did.
    if len(resolved) == len(SUBSTRATE_ISOZYMES):
        values['cyp_substrate_count'] = float(sum(resolved))
    return values


def _with_maximum(fields, name):
    def extract(rows):
        values = _mapped(rows[0], fields)
        # A maximum over only some endpoints would understate the risk, so the
        # aggregate is reported only when every component resolved.
        if values and len(values) == len(fields):
            values[name] = max(values.values())
        return values
    return extract


def _site_of_metabolism(prefix, extra=None):
    """Reduce per-atom site-of-metabolism rows to molecule-level numbers."""
    def extract(rows):
        values = {}
        probabilities = [n for n in (_number(row.get('prediction')) for row in rows) if n is not None]
        if probabilities:
            values[prefix + 'som_max_probability'] = max(probabilities)
            values[prefix + 'som_mean_probability'] = sum(probabilities) / len(probabilities)
        flags = [flag for flag in (_flag(row.get('prediction_binary')) for row in rows) if flag is not None]
        if flags:
            values[prefix + 'som_count'] = float(sum(flags))
        for source, name in (extra or {}).items():
            numbers = [n for n in (_number(row.get(source)) for row in rows) if n is not None]
            if numbers:
                values[name] = sum(numbers) / len(numbers)
        return values
    return extract


EXTRACTORS = {
    'cypstrate': _cypstrate,
    'cyplebrity': _with_maximum(INHIBITION, 'cyp_inhibition_risk'),
    'hitdexter3': _with_maximum(PROMISCUITY, 'promiscuity_risk'),
    'np_scout': lambda rows: _mapped(rows[0], {'probability': 'np_likeness'}),
    'skin_doctor_cp': lambda rows: _mapped(rows[0], {
        'p_sens_class': 'skin_sensitization_probability',
        'p_nonsens_class': 'skin_nonsensitization_probability'}),
    'fame3r': _site_of_metabolism(''),
    'awesom': _site_of_metabolism('awesom_', {'total_uncertainty': 'awesom_total_uncertainty'}),
}


def _job_id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,256}', value):
        raise ValueError('NERDD returned an invalid job identifier')
    return value


def _spec(module):
    if module not in MODULES:
        raise ValueError('Unsupported NERDD module')
    return MODULES[module]


def _form(value):
    return 'True' if value is True else 'False' if value is False else str(value)


def _request(context, method, path, *, accept=(200,), **kwargs):
    """Make one bounded request. Returns (status, JSON object or None)."""
    endpoint = context.service.endpoint.rstrip('/')
    deadline = time.monotonic() + REQUEST_DEADLINE_SECONDS
    submitting = method == 'POST'
    try:
        # No retries, redirects, or environment proxies: one request per invocation.
        with httpx.Client(timeout=httpx.Timeout(20, connect=5), follow_redirects=False,
                          transport=httpx.HTTPTransport(retries=0), trust_env=False) as client:
            with client.stream(method, endpoint + path, headers={'Accept': 'application/json'},
                               **kwargs) as response:
                if response.status_code not in accept:
                    raise http_error('NERDD request failed', response, response.iter_bytes,
                                     deadline=deadline,
                                     submission_rejected=submitting and response.status_code in REJECTED_STATUSES)
                content = bytearray()
                for chunk in response.iter_bytes():
                    content.extend(chunk)
                    if len(content) > MAX_RESPONSE_BYTES or time.monotonic() > deadline:
                        raise ValueError('NERDD response exceeded size or time bounds')
                status = response.status_code
    except DiagnosticError:
        raise
    except (httpx.HTTPError, ValueError) as exc:
        raise DiagnosticError('NERDD request failed or returned an invalid response') from exc
    if not content:
        return status, None
    try:
        body = json.loads(content)
    except ValueError as exc:
        raise DiagnosticError('NERDD returned a non-JSON response; check the service endpoint',
                              http_status=status) from exc
    if not isinstance(body, dict):
        raise DiagnosticError('NERDD returned a non-object response', http_status=status)
    return status, body


def submit(payload, context):
    spec = _spec(payload['module'])
    form = {'inputs': [row['smiles'] for row in payload['molecules']],
            **{key: _form(value) for key, value in spec['params'].items()}}
    _, job = _request(context, 'POST', '/' + spec['api_id'] + '/jobs', data=form)
    return {'remote_id': _job_id((job or {}).get('id'))}


def _rows_by_molecule(rows, molecules):
    """Group result rows under the SABLE molecule they belong to.

    NERDD numbers molecules with ``mol_id`` in submission order, which is the primary
    key. ``input_text`` echoes the submitted string, so when both are present they
    must agree: a disagreement means NERDD skipped, split or merged an input and every
    later ``mol_id`` may be shifted, so the batch fails instead of guessing.
    Without a usable ``mol_id`` the echo is the identity, but only when unambiguous.
    (``input_smiles`` is canonicalized by NERDD, so it is never an identity.)
    """
    by_text = {}
    for index, molecule in enumerate(molecules):
        by_text.setdefault(molecule['smiles'].strip(), []).append(index)
    grouped = {}
    for row in rows:
        index, echo = row.get('mol_id'), row.get('input_text')
        echo = echo.strip() if isinstance(echo, str) and echo.strip() else None
        if isinstance(index, int) and not isinstance(index, bool) and 0 <= index < len(molecules):
            # NERDD keeps numbering aligned for inputs it cannot parse, answering with a
            # placeholder echo ("user_input_N") and no parsed SMILES: nothing to compare.
            parsed = row.get('input_smiles') is not None
            if parsed and echo is not None and echo != molecules[index]['smiles'].strip():
                raise ValueError('NERDD result identity does not match the submitted molecule')
        else:
            matches = by_text.get(echo, []) if echo else []
            if len(matches) > 1:
                raise ValueError('NERDD result identity is ambiguous')
            index = matches[0] if matches else None
        if index is not None:
            grouped.setdefault(index, []).append(row)
    return grouped


def _read_results(remote_id, job, payload, context):
    molecules = payload['molecules']
    # NERDD treats an unknown entry count as infinite and advertises a next page
    # forever, so pagination is bounded independently of the server's hints.
    limit = len(molecules) + 5
    total = job.get('num_pages_total')
    known = isinstance(total, int) and not isinstance(total, bool) and total > 0
    if known:
        limit = min(limit, total)
    path = '/' + _spec(payload['module'])['api_id'] + '/jobs/' + remote_id + '/results'
    deadline = time.monotonic() + POLL_DEADLINE_SECONDS
    rows, complete = [], False
    for page in range(1, limit + 1):
        if time.monotonic() > deadline:
            raise DiagnosticError('NERDD result pagination exceeded its time bound')
        status, body = _request(context, 'GET', path, accept=(200, 202, 404), params={'page': page})
        if status == 202:
            return None  # The page is not ready yet; the next poll retries.
        if status == 404:
            # A completed job must have its first page, and every advertised page.
            if page == 1 or (known and page <= total):
                raise DiagnosticError('NERDD result page is missing', http_status=404)
            complete = True
            break
        data = (body or {}).get('data')
        if not isinstance(data, list) or any(not isinstance(row, dict) for row in data):
            raise ValueError('NERDD result page is invalid')
        rows.extend(data)
        if len(rows) > MAX_ROWS:
            raise ValueError('NERDD returned excess result rows')
        pagination = (body or {}).get('pagination')
        if (known and page == total) or not isinstance(pagination, dict) or not pagination.get('next_url'):
            complete = True
            break
    if not complete:
        # Never turn a truncated read into "no prediction" exclusions.
        raise ValueError('NERDD result pagination exceeded its bounds')
    return rows


def poll(remote_id, payload, context):
    remote_id = _job_id(remote_id)
    spec = _spec(payload['module'])
    _, job = _request(context, 'GET', '/' + spec['api_id'] + '/jobs/' + remote_id)
    job = job or {}
    status = str(job.get('status', '')).strip().lower()
    if status == 'failed':
        return failed_job('NERDD job failed for module ' + payload['module'], context,
                          details={'remote_id': remote_id})
    if status != 'completed':
        return {'status': 'running'}
    rows = _read_results(remote_id, job, payload, context)
    if rows is None:
        return {'status': 'running'}
    molecules = payload['molecules']
    extract = EXTRACTORS[payload['module']]
    measurements = []
    for index, group in sorted(_rows_by_molecule(rows, molecules).items()):
        if spec['level'] == 'molecule' and len(group) != 1:
            raise ValueError('NERDD returned several rows for one molecule')
        properties = extract(group)
        if properties:
            measurements.append({**molecules[index], 'properties': properties})
    accepted = {row['id'] for row in measurements}
    exclusions = [{'id': row['id'], 'reason': 'No NERDD prediction returned'}
                  for row in molecules if row['id'] not in accepted]
    if not measurements:
        return failed_job('NERDD returned no usable predictions', context,
                          details={'exclusions': exclusions, 'remote_id': remote_id})
    return {'status': 'partial' if exclusions else 'succeeded', 'result': {
        'kind': 'molecular_properties', 'provider': 'nerdd', 'module': payload['module'],
        'level': spec['level'], 'measurements': measurements, 'exclusions': exclusions}}
