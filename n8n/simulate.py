"""Offline-first envelope validator/signer. Network requires explicit --send."""
import argparse
import hashlib
import hmac
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from uuid import UUID, uuid4

ROOT = Path(__file__).resolve().parent


def canonical_uuid(value):
    return isinstance(value, str) and str(UUID(value)) == value


def validate(envelope):
    if not isinstance(envelope, dict) or set(envelope) != {'event', 'journey_id', 'data'}:
        raise ValueError('Expected exactly event, journey_id, data')
    if not isinstance(envelope['event'], str) or not envelope['event']:
        raise ValueError('Non-empty event string required')
    if envelope['journey_id'] is not None and not canonical_uuid(envelope['journey_id']):
        raise ValueError('Canonical journey UUID required')
    if not isinstance(envelope['data'], dict):
        raise ValueError('data must be an object')


def body_bytes(envelope):
    validate(envelope)
    return json.dumps(envelope, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()


def sign(body, path, secret, request_id, timestamp=None):
    if not secret:
        raise ValueError('Set WEBHOOK_SECRET in the environment')
    if not canonical_uuid(request_id):
        raise ValueError('Canonical request UUID required')
    timestamp = str(int(time.time()) if timestamp is None else timestamp)
    message = f'{timestamp}.{request_id}.{path}.'.encode() + body
    digest = hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()
    return {'Content-Type': 'application/json', 'x-webhook-timestamp': timestamp,
            'x-webhook-request-id': request_id, 'x-webhook-signature': 'sha256=' + digest}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def send(url, body, headers):
    parsed = urllib.parse.urlsplit(url)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc or parsed.username or parsed.password:
        raise ValueError('Explicit HTTP(S) base URL without credentials required')
    request = urllib.request.Request(url, data=body, headers=headers, method='POST')
    opener = urllib.request.build_opener(NoRedirect())
    try:
        with opener.open(request, timeout=30) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fixture', type=Path, default=ROOT / 'fixtures/happy-path.json')
    parser.add_argument('--index', type=int, default=0, help='Send/sign one event; prerequisites are manual')
    parser.add_argument('--sign', action='store_true', help='Print signed request; never sends')
    parser.add_argument('--send', action='store_true', help='Explicitly permit ONE network request')
    parser.add_argument('--base-url', help='Origin only, e.g. http://localhost:5678')
    parser.add_argument('--target', choices=('webhook', 'backend'), default='webhook')
    parser.add_argument('--request-id', help='Reuse on retry of identical body/path')
    parser.add_argument('--journey-id', help='Use journey ID returned by onboarding')
    parser.add_argument('--plan-id', help='Use generated learning plan ID')
    args = parser.parse_args()
    events = json.loads(args.fixture.read_text(encoding='utf-8'))
    for item in events:
        if not re.fullmatch(r'WF-(0[1-9]|1[0-4])', item['workflow']):
            raise ValueError('Unknown workflow')
        validate(item['envelope'])
    print(f'Validated {len(events)} synthetic events; mode: {"SEND ONE" if args.send else "OFFLINE"}')
    if not (args.sign or args.send):
        print(json.dumps(events, indent=2))
        return
    if not 0 <= args.index < len(events):
        raise ValueError('Fixture index out of range')
    item = events[args.index]
    envelope = item['envelope']
    if args.journey_id and envelope['journey_id'] is not None:
        envelope['journey_id'] = args.journey_id
    if args.plan_id:
        if not canonical_uuid(args.plan_id):
            raise ValueError('Canonical plan UUID required')
        envelope['data']['plan_id'] = args.plan_id
    path = '/automation/' + item['workflow']
    body = body_bytes(envelope)
    headers = sign(body, path, os.environ.get('WEBHOOK_SECRET', ''), args.request_id or str(uuid4()))
    print(json.dumps({'signed_path': path, 'headers': headers, 'body': body.decode()}, indent=2))
    if args.send:
        if not args.base_url:
            raise ValueError('--send requires --base-url; nothing sent')
        base = urllib.parse.urlsplit(args.base_url)
        if base.path not in ('', '/') or base.query or base.fragment:
            raise ValueError('Base URL must be an origin, without path/query/fragment')
        destination = path if args.target == 'backend' else '/webhook/journey/' + item['workflow'].lower()
        status, response = send(args.base_url.rstrip('/') + destination, body, headers)
        print(f'HTTP {status}')
        print(response.decode('utf-8', errors='replace'))
        if status >= 400:
            raise SystemExit(1)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, KeyError, OSError) as error:
        raise SystemExit(str(error)) from None
