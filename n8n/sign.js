// Only fixed internal events and allowlisted metadata enter this signer.
const crypto = require('crypto');
const path = '__PATH__';
const secret = $env.WEBHOOK_SECRET;
if (!secret) throw new Error('Webhook authentication is not configured');
const uuid = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const output = [];
for (const item of $input.all()) {
    const row = item.json;
    __ENVELOPE__
    const body = JSON.stringify(envelope);
    const timestamp = String(Math.floor(Date.now() / 1000));
    const requestId = crypto.randomUUID();
    const signature = 'sha256=' + crypto.createHmac('sha256', secret)
        .update(`${timestamp}.${requestId}.${path}.${body}`, 'utf8').digest('hex');
    output.push({json: {ok: true, body, path, headers: {
        'x-webhook-timestamp': timestamp, 'x-webhook-request-id': requestId,
        'x-webhook-signature': signature
    }}});
}
return output;
