"""Single-request HEALER API submission and polling adapters."""
import json
import time
from urllib.parse import quote

import requests
from rdkit import rdBase
from sable_runtime.science import canonical, filter_library
from sable_runtime.enumeration import yield_summary
from sable_runtime.diagnostics import DiagnosticError, failed_job, http_error


MAX_RESPONSE_BYTES = 32_000_000
READ_DEADLINE_SECONDS = 100
REJECTED_STATUSES = {400, 401, 403, 404, 405, 413, 415, 422, 429}


def _http_error(response, deadline):
    return http_error('HEALER API request failed', response,
        lambda: response.iter_content(chunk_size=8192), deadline=deadline,
        submission_rejected=response.status_code in REJECTED_STATUSES)


def _request(method, path, context, **kwargs):
    endpoint = context.service.endpoint.rstrip('/')
    headers = {}
    secret = getattr(context, 'secret', None)
    if secret is not None:
        headers['Authorization'] = f'Bearer {secret.get_secret_value()}'
    response = None
    deadline = time.monotonic() + READ_DEADLINE_SECONDS
    try:
        # No retries or redirects: each runtime invocation makes one bounded request.
        response = requests.request(method, endpoint + path, headers=headers,
                                    timeout=(5, 30), allow_redirects=False, stream=True, **kwargs)
        if 400 <= response.status_code <= 599:
            raise _http_error(response, deadline)
        response.raise_for_status()
        if not 200 <= response.status_code < 300:
            raise ValueError('HEALER API returned an unexpected HTTP status')
        content = bytearray()
        for chunk in response.iter_content(chunk_size=8192):
            if time.monotonic() >= deadline:
                raise requests.Timeout('Response read deadline exceeded')
            if len(content) + len(chunk) > MAX_RESPONSE_BYTES:
                raise ValueError('HEALER API response exceeds byte limit')
            content.extend(chunk)
        if time.monotonic() >= deadline:
            raise requests.Timeout('Response read deadline exceeded')
        value = json.loads(content)
    except requests.RequestException as exc:
        raise DiagnosticError('HEALER API request failed',
            http_status=response.status_code if response is not None else None) from exc
    except ValueError as exc:
        raise DiagnosticError('HEALER API returned an invalid response',
            http_status=response.status_code if response is not None else None) from exc
    finally:
        if response is not None:
            response.close()
    if not isinstance(value, dict):
        raise ValueError('HEALER API returned a non-object response')
    return value


def submit(payload, context):
    mode = payload['mode']
    if mode not in {'MoleculeHEALER', 'SiteHEALER', 'FragmentHEALER'}:
        raise ValueError('Unsupported HEALER API mode')
    route = '/enumerate/site' if mode == 'SiteHEALER' else '/enumerate/molecule'
    submitted = _request('POST', route, context, json=payload['api_request'])
    remote_id = submitted.get('job_id')
    if not isinstance(remote_id, str) or not remote_id.strip():
        raise ValueError('HEALER API submission did not return a string job_id')
    if str(submitted.get('status', '')).strip().lower() != 'submitted':
        raise ValueError('HEALER API submission returned an unexpected status')
    return {'remote_id': remote_id}


def _library(response, remote_id, payload, context):
    result = response.get('result')
    rows = result.get('complete') if isinstance(result, dict) else None
    if not isinstance(rows, list):
        raise ValueError('HEALER API success response is missing result.complete')
    if any(not isinstance(row, dict) or 'Product' not in row for row in rows):
        raise ValueError('HEALER API result.complete is missing Product')
    retained = rows[:payload['max_total_products']]
    products = [row['Product'] if isinstance(row['Product'], str) else '' for row in retained]
    starting = canonical(payload['starting_smiles'])
    constraints = payload['constraints']
    candidates, exclusions = filter_library(products, starting, constraints)
    request = payload['api_request']
    seed_sent = 'random_seed' in request
    return {'kind': 'candidate_library', 'starting_smiles': starting, 'candidates': candidates,
            'constraints': constraints, 'exclusions': exclusions,
            'enumeration': yield_summary(payload['max_total_products'], len(rows), len(retained), candidates, exclusions),
            'provenance': {'tool': 'HEALER', 'execution_mode': 'api',
                           'rdkit_version': rdBase.rdkitVersion,
                           'stock': payload['stock'], 'mode': payload['mode'],
                           'requested_seed': request.get('random_seed'), 'seed_sent': seed_sent,
                           # Upstream reports rows/stats, not effective parameters.
                           # Its server limits can clamp a valid submitted request.
                           'seed_applied': None if seed_sent and request['random_seed'] >= 0 else False,
                           'requested_parameters': request, 'effective_parameters': None,
                           **{key: request[key] for key in ('n_compositions', 'max_bbs_per_frag') if key in request},
                           'max_total_products': payload['max_total_products'],
                           'reaction_tags': payload['reaction_tags'],
                           'source_count': len(rows), 'retained_source_count': len(retained),
                           'reaction_rows': retained, 'stats': result.get('stats', {}),
                           'remote_job': {'service': 'healer-api', 'remote_id': remote_id,
                                          'endpoint': context.service.endpoint.rstrip('/'),
                                          'status': response['status']}}}


def poll(remote_id, payload, context):
    response = _request('GET', '/jobs/' + quote(remote_id, safe=''), context)
    if 'job_id' in response and response['job_id'] != remote_id:
        raise ValueError('HEALER API returned a different job_id')
    status = str(response.get('status', '')).strip().lower()
    if status in {'pending', 'received', 'started', 'progress', 'retry'}:
        return {'status': 'running'}
    if status == 'failure':
        return failed_job('HEALER enumeration failed', context,
                          provider_error={'error': response.get('error')}, details={'remote_id':remote_id})
    if status == 'revoked':
        return {'status': 'cancelled'}
    if status == 'success':
        return {'status': 'succeeded', 'result': _library(response, remote_id, payload, context)}
    raise ValueError('HEALER API returned an unknown job status')
