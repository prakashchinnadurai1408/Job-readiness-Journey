"""Reproducibly build inactive n8n exports; standard library only."""
import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

ROOT = Path(__file__).resolve().parent
CATALOGUE = [
    ('Onboard & Start Journey', 'candidate.registered'),
    ('Psychometric & Role Recommendations', 'psychometric.submitted'),
    ('JD Assessment Assignment', 'role.selected'),
    ('JD Gate Decision', 'jd.scored'),
    ('Learning Track A', 'learning.assign'),
    ('AI Interview Assignment', 'interview.assign'),
    ('Interview Gate Decision', 'interview.scored'),
    ('Learning Track B', 'learning.assign'),
    ('Loop Controller', 'learning.completed'),
    ('Readiness Snapshot', 'readiness.requested'),
    ('Job Search & Match', 'jobs.requested'),
    ('Job Link Dispatch', 'dispatch.requested'),
    ('Nudges & Reminders', 'nudge.requested'),
    ('Error & Audit', 'workflow.failed'),
]


def node(name, kind, parameters, x, y=0, version=1):
    return {'id': str(uuid5(NAMESPACE_URL, name)), 'name': name,
            'type': 'n8n-nodes-base.' + kind, 'typeVersion': version,
            'position': [x, y], 'parameters': parameters, 'retryOnFail': False}


def code(name, source, x, y=0):
    return node(name, 'code', {'jsCode': source}, x, y, 2)


def condition(name, expression, x, y=0):
    return node(name, 'if', {'conditions': {'options': {'caseSensitive': True,
                'leftValue': '', 'typeValidation': 'strict', 'version': 2},
                'conditions': [{'id': name, 'leftValue': expression, 'rightValue': True,
                                'operator': {'type': 'boolean', 'operation': 'true',
                                             'singleValue': True}}],
                'combinator': 'and'}, 'options': {}}, x, y, 2.2)


def http(name, x, y=0):
    return node(name, 'httpRequest', {
        'method': 'POST', 'url': "={{ $env.BACKEND_URL.replace(/\\/$/, '') + $json.path }}",
        'sendHeaders': True, 'headerParameters': {'parameters': [
            {'name': k, 'value': "={{ $json.headers['" + k + "'] }}"}
            for k in ('x-webhook-timestamp', 'x-webhook-request-id', 'x-webhook-signature')]},
        'sendBody': True, 'contentType': 'raw', 'rawContentType': 'application/json',
        'body': '={{ $json.body }}', 'options': {'timeout': 30000,
            'redirect': {'redirect': {'followRedirects': False}},
            'response': {'response': {'fullResponse': True, 'neverError': True,
                                      'responseFormat': 'json'}}}}, x, y, 4.2)


def signer(path, envelope):
    return (ROOT / 'sign.js').read_text().replace('__PATH__', path).replace('__ENVELOPE__', envelope)


def build(number):
    wf = f'WF-{number:02d}'
    title, event = CATALOGUE[number - 1]
    path = '/automation/' + wf
    nodes, connections = [], {}

    def add(n):
        nodes.append(n)
        return n['name']

    def link(a, b, output=0):
        outputs = connections.setdefault(a, {'main': []})['main']
        while len(outputs) <= output:
            outputs.append([])
        outputs[output].append({'node': b, 'type': 'main', 'index': 0})

    add(node('Signed webhook', 'webhook', {'httpMethod': 'POST',
        'path': 'journey/' + wf.lower(), 'responseMode': 'responseNode',
        'options': {'rawBody': True}}, 0, version=2))
    nodes[-1]['webhookId'] = str(uuid5(NAMESPACE_URL, wf))
    add(code('Verify exact bytes', (ROOT / 'verify.js').read_text().replace('__PATH__', path), 220))
    add(condition('Authenticated', '={{ $json.ok === true }}', 440))
    add(http('Backend canonical receipt', 660))
    # Network errors are explicit 502 responses, never a successful acknowledgement.
    nodes[-1]['onError'] = 'continueRegularOutput'
    add(code('Normalize backend response', """const r = $input.first().json;
return [{json: Number.isInteger(r.statusCode) ? r :
 {statusCode: 502, body: {detail: 'Backend unavailable; retry with the same request ID'}}}];""", 880))
    add(node('Respond with backend status', 'respondToWebhook', {
        'respondWith': 'json', 'responseBody': '={{ $json.body }}',
        'options': {'responseCode': '={{ $json.statusCode }}'}}, 1100, version=1.4))
    for a, b in [('Signed webhook', 'Verify exact bytes'), ('Verify exact bytes', 'Authenticated'),
                 ('Authenticated', 'Backend canonical receipt'),
                 ('Backend canonical receipt', 'Normalize backend response'),
                 ('Normalize backend response', 'Respond with backend status')]:
        link(a, b)
    link('Authenticated', 'Respond with backend status', 1)
    if number in (4, 7):
        decision = 'INTERVIEW' if number == 4 else 'ROLE_FIT'
        add(condition('Gate passed', "={{ $json.statusCode >= 200 && $json.statusCode < 300 && $json.body.decision === '" + decision + "' }}", 1320))
        link('Respond with backend status', 'Gate passed')
        for branch, text in enumerate(('Pass: backend owns next assignment', 'Pending or learning: backend owns transition')):
            add(code(text, 'return $input.all();', 1540, branch * 160))
            link('Gate passed', text, branch)
    extend(number, path, add, link)
    return {'name': wf + ' - ' + title, 'active': False, 'nodes': nodes,
            'connections': connections, 'settings': {'executionOrder': 'v1',
                'timezone': 'UTC', 'saveDataSuccessExecution': 'none',
                'saveDataErrorExecution': 'none', 'saveManualExecutions': False},
            'pinData': {}, 'tags': []}


def extend(number, path, add, link):
    if number in (9, 11, 13):
        weekly = number == 11
        add(node('Read-only schedule', 'scheduleTrigger', {'rule': {'interval': [
            {'field': 'weeks', 'triggerAtDay': [1], 'triggerAtHour': 8}
            if weekly else {'field': 'days', 'triggerAtHour': 8}]}}, 0, 400, 1.2))
        queries = {
            9: ("SELECT j.id AS journey_id, p.id AS plan_id FROM journey j "
              "JOIN learning_plan p ON p.journey_id = j.id "
              "WHERE j.state::text = ANY($1::text[]) "
              "AND p.status = $2 AND p.quiz_passed = true ORDER BY j.id, p.id LIMIT $3",
              "={{ [['LEARNING_A','LEARNING_B'], 'COMPLETED', 100] }}"),
            11: ("SELECT id AS journey_id FROM journey WHERE state::text = ANY($1::text[]) "
               "ORDER BY id LIMIT $2", "={{ [['ROLE_FIT','JOB_MATCHING'], 100] }}"),
            13: ("SELECT id AS journey_id FROM journey WHERE state::text = ANY($1::text[]) "
               "AND updated_at < CURRENT_TIMESTAMP - INTERVAL '1 day' "
               "ORDER BY id LIMIT $2",
               "={{ [['JD_ASSESSMENT','LEARNING_A','AI_INTERVIEW','LEARNING_B'], 100] }}"),
        }
        query, values = queries[number]
        read = node('Read eligible journey IDs', 'postgres', {'operation': 'executeQuery',
            'query': query, 'options': {'queryReplacement': values}}, 220, 400, 2.6)
        read['credentials'] = {'postgres': {'id': 'journey-readonly', 'name': 'journey-readonly'}}
        add(read)
        event = 'retry.requested' if number == 9 else CATALOGUE[number - 1][1]
        data = '{plan_id: row.plan_id}' if number == 9 else '{}'
        envelope = ("if (typeof row.journey_id !== 'string' || !uuid.test(row.journey_id)) "
                  "throw new Error('Invalid scheduled journey ID');\n"
                  + ("if (!uuid.test(row.plan_id)) throw new Error('Invalid plan ID');\n"
                     if number == 9 else "")
                  + "const envelope = {event: '" + event + "', journey_id: row.journey_id, "
                  "data: " + data + "};")
        add(code('Sign scheduled envelopes', signer(path, envelope), 440, 400))
        add(http('Submit scheduled receipts', 660, 400))
        for a, b in [('Read-only schedule', 'Read eligible journey IDs'),
                   ('Read eligible journey IDs', 'Sign scheduled envelopes'),
                   ('Sign scheduled envelopes', 'Submit scheduled receipts')]:
            link(a, b)
    if number in (5, 8):
        add(condition('Learning accepted', '={{ $json.statusCode >= 200 && $json.statusCode < 300 }}', 1320))
        link('Respond with backend status', 'Learning accepted')
        add(code('Preserve polling context', """const e = JSON.parse($('Verify exact bytes').first().json.body);
const result = $input.first().json.body;
return e.journey_id && result.plan_id ?
 [{json: {journey_id: e.journey_id, plan_id: result.plan_id}}] : [];""", 1540))
        add(node('Wait five minutes once', 'wait', {'resume': 'timeInterval',
            'amount': 5, 'unit': 'minutes'}, 1760, version=1.1))
        add(code('Sign delayed retry request', signer('/automation/WF-09', """
if (!uuid.test(row.journey_id) || !uuid.test(row.plan_id))
 throw new Error('Invalid retry context');
const envelope = {event: 'retry.requested', journey_id: row.journey_id,
 data: {plan_id: row.plan_id}};"""), 1980))
        add(http('Request eligible learning retry', 2200))
        for a, b in [('Learning accepted', 'Preserve polling context'),
                   ('Preserve polling context', 'Wait five minutes once'),
                   ('Wait five minutes once', 'Sign delayed retry request'),
                   ('Sign delayed retry request', 'Request eligible learning retry')]:
            link(a, b)
    if number == 14:
        add(node('Sanitized error trigger', 'errorTrigger', {}, 0, 400))
        add(code('Sign sanitized failure', signer(path, """
const envelope = {event: 'workflow.failed', journey_id: null, data: {}};"""), 220, 400))
        add(http('Record failure audit', 440, 400))
        link('Sanitized error trigger', 'Sign sanitized failure')
        link('Sign sanitized failure', 'Record failure audit')


def main():
    output = ROOT / 'workflows'
    output.mkdir(exist_ok=True)
    for number in range(1, 15):
        (output / f'WF-{number:02d}.json').write_text(
            json.dumps(build(number), indent=2) + '\n')
    from fixtures import generate as fixtures
    from postman import generate as postman
    fixtures()
    postman()
    print('Generated 14 inactive workflows, fixtures and Postman collection in n8n/')


if __name__ == '__main__':
    main()
