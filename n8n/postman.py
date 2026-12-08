"""Generate a Postman v2.1 collection without credentials or secrets."""
import json
from pathlib import Path
from build_workflows import CATALOGUE
from fixtures import happy_path, learning_path

ROOT = Path(__file__).resolve().parent
SCRIPT = r"""
const CryptoJS = require('crypto-js');
const secret = pm.environment.get('WEBHOOK_SECRET');
if (!secret) throw new Error('Set WEBHOOK_SECRET in a private local environment');
const body = pm.variables.replaceIn(pm.request.body.raw);
pm.request.body.update(body);
const wf = pm.info.requestName.slice(0, 5);
const path = '/automation/' + wf;
// Preserve ID for identical retries; reject changed content under the same ID.
const key = 'receipt_' + wf;
const fingerprint = CryptoJS.SHA256(path + '.' + body).toString();
let id = pm.environment.get(key);
if (id && pm.environment.get(key + '_hash') !== fingerprint)
    throw new Error('Body changed: clear receipt_' + wf + ' for a new operation');
if (!id) {
    id = pm.variables.replaceIn('{{$guid}}').toLowerCase();
    pm.environment.set(key, id);
    pm.environment.set(key + '_hash', fingerprint);
}
const timestamp = String(Math.floor(Date.now() / 1000));
const signature = CryptoJS.HmacSHA256(timestamp + '.' + id + '.' + path + '.' + body, secret).toString();
for (const [key, value] of Object.entries({
    'Content-Type': 'application/json', 'x-webhook-timestamp': timestamp,
    'x-webhook-request-id': id, 'x-webhook-signature': 'sha256=' + signature
})) pm.request.headers.upsert({key, value});
""".strip()


def generate():
    samples = {e['workflow']: e['envelope'] for e in learning_path() + happy_path()}
    items = []
    for number, (title, event) in enumerate(CATALOGUE, 1):
        wf = f'WF-{number:02d}'
        envelope = samples[wf]
        if envelope['journey_id']:
            envelope = dict(envelope, journey_id='{{journey_id}}')
        items.append({'name': wf + ' ' + title, 'request': {
            'method': 'POST', 'header': [],
            'body': {'mode': 'raw', 'raw': json.dumps(envelope, indent=2),
                     'options': {'raw': {'language': 'json'}}},
            'url': '{{N8N_URL}}/webhook/journey/' + wf.lower(),
            'description': 'Signed for /automation/' + wf + ', not the public webhook path.'}})
    collection = {'info': {'name': 'Journey automation (inactive workflow contract)',
        'schema': 'https://schema.getpostman.com/json/collection/v2.1.0/collection.json',
        'description': 'Set N8N_URL, journey_id and WEBHOOK_SECRET privately. See n8n/README.md.'},
        'event': [{'listen': 'prerequest', 'script': {'type': 'text/javascript',
                                                   'exec': SCRIPT.splitlines()}}],
        'variable': [{'key': 'N8N_URL', 'value': 'http://localhost:5678'},
                     {'key': 'journey_id', 'value': ''}], 'item': items}
    (ROOT / 'journey.postman_collection.json').write_text(json.dumps(collection, indent=2) + '\n')


if __name__ == '__main__':
    generate()
