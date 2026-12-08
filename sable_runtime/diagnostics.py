"""Bounded, redacted error records for owned campaign activity and server logs."""
import json
import logging
import os
from pathlib import Path
import re
import time
import traceback
from urllib.parse import urlsplit, urlunsplit


class DiagnosticError(RuntimeError):
    def __init__(self, message, *, http_status=None, provider_error=None,
                 details=None, submission_rejected=False):
        super().__init__(message)
        self.http_status = http_status
        self.provider_error = provider_error
        self.details = details
        self.submission_rejected = submission_rejected


def http_error(message, response, chunks, *, deadline, submission_rejected=False):
    """Retain a bounded error response before requests/httpx closes its stream."""
    content, body, details = bytearray(), None, {}
    try:
        for chunk in chunks():
            if time.monotonic() >= deadline or len(content) + len(chunk) > 32768:
                details['response_truncated'] = True
                break
            content.extend(chunk)
        if content and not details.get('response_truncated'):
            try:
                body = json.loads(content)
            except (ValueError, UnicodeError):
                # Redact complete secret values before the final text-length bound.
                body = {'message': content.decode('utf-8', errors='replace')}
    except Exception as exc:
        details['response_body_error'] = type(exc).__name__
    request_id = response.headers.get('x-request-id')
    if isinstance(request_id, str):
        details['request_id'] = request_id
    return DiagnosticError(message, http_status=response.status_code,
        provider_error=body, details=details, submission_rejected=submission_rejected)


def failed_job(message, context, *, provider_error=None, details=None, phase='poll'):
    """Keep an explicitly failed remote computation terminal, with its explanation."""
    error = DiagnosticError(message, provider_error=provider_error, details=details)
    return {'status': 'failed', 'diagnostics': capture_error(error, phase=phase,
        secrets=(getattr(context, 'secret', None),))}


def _redactor(secrets):
    values = [value.get_secret_value() if hasattr(value, 'get_secret_value') else value
              for value in secrets if value is not None]
    values += [value for name, value in os.environ.items() if re.search(
        r'TOKEN|SECRET|PASSWORD|API_KEY|APIKEY|PRIVATE_KEY|CREDENTIAL|DATABASE_URL|REDIS_URL|CONNECTION_STRING', name, re.I)]
    values = sorted({value for value in values if isinstance(value, str) and len(value) >= 4}, key=len, reverse=True)

    def redact(value):
        text = str(value)
        for secret in values:
            text = text.replace(secret, '[REDACTED]')
        text = re.sub(r'(?i)\b(Bearer|Basic)\s+[^\s\"\',;]+', r'\1 [REDACTED]', text)
        text = re.sub(r'''(?ix)(\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|password|secret|authorization)["']?\s*[:=]\s*)("[^"]*"|'[^']*'|[^\s,;&]+)''',
                      r'\1[REDACTED]', text)
        def url(match):
            try:
                parsed = urlsplit(match.group())
                host = parsed.netloc.rsplit('@', 1)[-1]
                return urlunsplit((parsed.scheme, host, parsed.path,
                                   'REDACTED' if parsed.query else '', ''))
            except ValueError:
                return '[REDACTED URL]'
        text = re.sub(r'https?://[^\s\"\'<>]+', url, text)
        return text[:1500] + ('…' if len(text) > 1500 else '')
    return redact


def _safe_value(value, redact, depth=0):
    if depth > 5:
        return '[truncated]'
    if isinstance(value, dict):
        return {redact(key): ('[REDACTED]' if re.search(r'token|secret|password|api.?key|authorization|cookie', str(key), re.I)
                              else _safe_value(item, redact, depth+1))
                for key, item in list(value.items())[:20]}
    if isinstance(value, (list, tuple)):
        return [_safe_value(item, redact, depth+1) for item in value[:12]]
    if value is None or type(value) in (int, bool):
        return value
    return redact(value)


def _provider_fields(value, depth=0):
    """Keep error explanations, never echoed inputs, headers or response payloads."""
    if depth > 5:
        return '[truncated]'
    if isinstance(value, dict):
        return {key: _provider_fields(item, depth+1) for key, item in value.items()
                if key in {'error', 'message', 'detail', 'code', 'type', 'msg', 'loc', 'param', 'reason'}}
    if isinstance(value, list):
        return [_provider_fields(item, depth+1) for item in value[:12]]
    return value if value is None or isinstance(value, (str, int, bool)) else None


def capture_error(error, *, phase, secrets=(), context=None):
    """Preserve causes (including suppressed ones), without locals or unbounded bodies."""
    redact = _redactor(secrets)
    record = {'phase': redact(phase), 'exception_type': redact(type(error).__name__), 'message': redact(error)}
    causes, seen, current = [], set(), error
    while current is not None and id(current) not in seen and len(seen) < 4:
        seen.add(id(current))
        if current is not error:
            causes.append({'exception_type': redact(type(current).__name__), 'message': redact(current)})
        response = getattr(current, 'response', None)
        status = getattr(current, 'http_status', None) or getattr(current, 'status_code', None)
        if status is None and response is not None:
            status = getattr(response, 'status_code', None)
        if type(status) is int and 100 <= status <= 599:
            record.setdefault('http_status', status)
        body = getattr(current, 'provider_error', None)
        if body is None:
            body = getattr(current, 'body', None)
        if body is None and response is not None:
            # Inspect only an already buffered body. Error capture must never do I/O.
            content = getattr(response, '_content', None)
            if isinstance(content, (str, bytes)) and len(content) <= 32768:
                try:
                    body = json.loads(content)
                except (ValueError, UnicodeError):
                    pass
        if isinstance(body, str):
            body = {'message': body}
        if isinstance(body, (dict, list)):
            record.setdefault('provider_error', _safe_value(_provider_fields(body), redact))
        if isinstance(getattr(current, 'details', None), dict):
            record.setdefault('details', _safe_value(current.details, redact))
        current = current.__cause__ or current.__context__
    if causes:
        record['causes'] = causes
    frames = traceback.extract_tb(error.__traceback__)[-8:]
    if frames:
        record['traceback'] = [{'file': redact(Path(frame.filename).name), 'line': frame.lineno,
                                'function': redact(frame.name)} for frame in frames]
    if context:
        record['context'] = _safe_value(context, redact)
    # Keep diagnostics bounded even when an SDK supplies a deeply nested error.
    for field in ('details', 'provider_error', 'context', 'traceback', 'causes'):
        if len(json.dumps(record)) <= 24000:
            break
        record.pop(field, None)
        record['truncated'] = True
    logging.getLogger('sable_runtime.errors').error('%s', json.dumps(record))
    return record
