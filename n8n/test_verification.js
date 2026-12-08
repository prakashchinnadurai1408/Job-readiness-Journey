// Offline verification harness; no n8n service or network needed.
const assert = require('node:assert/strict');
const crypto = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
const source = fs.readFileSync(path.join(__dirname, 'verify.js'), 'utf8')
    .replace('__PATH__', '/automation/WF-04');
const verify = new AsyncFunction('$input', '$env', 'require', source);
const secret = crypto.randomBytes(32).toString('hex');
const requestId = crypto.randomUUID();
const body = Buffer.from(' {"event":"jd.scored", "journey_id":null,"data":{"note":"£"}}\n');
function headers(raw = body, signedPath = '/automation/WF-04', age = 0) {
    const timestamp = String(Math.floor(Date.now() / 1000) - age);
    const digest = crypto.createHmac('sha256', secret)
        .update(`${timestamp}.${requestId}.${signedPath}.`).update(raw).digest('hex');
    return {'x-webhook-timestamp': timestamp, 'x-webhook-request-id': requestId,
        'x-webhook-signature': 'sha256=' + digest};
}
async function check(raw, h, env = {WEBHOOK_SECRET: secret}) {
    return (await verify.call({helpers: {getBinaryDataBuffer: async () => raw}},
        {first: () => ({json: {headers: h}})}, env, require))[0].json;
}
async function main() {
    const valid = await check(body, headers());
    assert.equal(valid.ok, true);
    assert.deepEqual(Buffer.from(valid.body), body);
    assert.equal(valid.path, '/automation/WF-04');
    assert.equal((await check(Buffer.concat([body, Buffer.from(' ')]), headers())).statusCode, 401);
    assert.equal((await check(body, headers(body, '/webhook/journey/wf-04'))).statusCode, 401);
    assert.equal((await check(body, headers(body, '/automation/WF-04', 301))).statusCode, 401);
    assert.equal((await check(body, {})).statusCode, 401);
    assert.equal((await check(body, headers(), {})).statusCode, 503);
    const changedId = {...headers(), 'x-webhook-request-id': crypto.randomUUID()};
    assert.equal((await check(body, changedId)).statusCode, 401);
    const invalidEnvelope = Buffer.from('{"event":"x","journey_id":null,"data":[],"extra":1}');
    assert.equal((await check(invalidEnvelope, headers(invalidEnvelope))).statusCode, 422);
    const badUtf8 = Buffer.from([0xff]);
    assert.equal((await check(badUtf8, headers(badUtf8))).statusCode, 422);
    const oversized = Buffer.alloc(262145);
    assert.equal((await check(oversized, headers(oversized))).statusCode, 413);
    console.log('Raw-byte verification checks passed (offline)');
}
main().catch(error => { console.error(error); process.exitCode = 1; });
