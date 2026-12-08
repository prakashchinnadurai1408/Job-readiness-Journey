// Raw-body verification runs before every external HTTP request.
const crypto = require('crypto');
const path = '__PATH__';
const deny = (statusCode, detail) => [{json: {ok: false, statusCode, body: {detail}}}];
const secret = $env.WEBHOOK_SECRET;
if (!secret) return deny(503, 'Webhook authentication is not configured');
const h = $input.first().json.headers || {};
const timestamp = h['x-webhook-timestamp'] || '';
const requestId = h['x-webhook-request-id'] || '';
const signature = h['x-webhook-signature'] || '';
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
if (!uuid.test(requestId) || !/^[0-9]+$/.test(timestamp) ||
    Math.abs(Date.now() / 1000 - Number(timestamp)) > 300 ||
    !/^sha256=[0-9a-f]{64}$/.test(signature)) return deny(401, 'Invalid webhook signature');
let raw;
try { raw = await this.helpers.getBinaryDataBuffer(0, 'data'); }
catch (_) { return deny(400, 'Raw request bytes required'); }
if (raw.length > 262144) return deny(413, 'Request too large');
const digest = crypto.createHmac('sha256', secret)
    .update(`${timestamp}.${requestId}.${path}.`).update(raw).digest('hex');
const expected = Buffer.from('sha256=' + digest, 'ascii');
const actual = Buffer.from(signature, 'ascii');
if (actual.length !== expected.length || !crypto.timingSafeEqual(actual, expected))
    return deny(401, 'Invalid webhook signature');
// Reject non-UTF8 encodings rather than silently changing bytes on forwarding.
const body = raw.toString('utf8');
if (!Buffer.from(body, 'utf8').equals(raw)) return deny(422, 'UTF-8 JSON required');
let envelope;
try { envelope = JSON.parse(body); } catch (_) { return deny(422, 'Invalid JSON'); }
if (!envelope || Array.isArray(envelope) ||
    Object.keys(envelope).sort().join(',') !== 'data,event,journey_id' ||
    typeof envelope.event !== 'string' || !envelope.event ||
    !(envelope.journey_id === null || (typeof envelope.journey_id === 'string' && uuid.test(envelope.journey_id))) ||
    !envelope.data || typeof envelope.data !== 'object' || Array.isArray(envelope.data))
    return deny(422, 'Invalid automation envelope');
return [{json: {ok: true, body, path, headers: {
    'x-webhook-timestamp': timestamp, 'x-webhook-request-id': requestId,
    'x-webhook-signature': signature
}}}];
