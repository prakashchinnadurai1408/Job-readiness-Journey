"""Synthetic contract fixtures, not database seed data or delivery claims."""
import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

ROOT = Path(__file__).resolve().parent
IDS = {name: str(uuid5(NAMESPACE_URL, 'journey-fixture/' + name))
       for name in ('candidate', 'journey', 'role', 'jd1', 'jd2', 'plan')}


def entry(number, event, data, journey=True, label=None):
    return {'workflow': f'WF-{number:02d}', 'label': label or event,
            'envelope': {'event': event, 'journey_id': IDS['journey'] if journey else None,
                         'data': data}}


def happy_path():
    return [
        entry(1, 'candidate.registered', {'candidate_id': IDS['candidate']}, False),
        entry(2, 'psychometric.submitted', {
            'traits': {'conscientiousness': 88}, 'aptitude': {'numerical': 91},
            'interests': {'software': 94}, 'education': 'Synthetic engineering degree'}),
        entry(3, 'role.selected', {'role_id': IDS['role']}),
        entry(4, 'jd.scored', {'a1_score': 94, 'a2_score': 96}),
        entry(6, 'interview.requested', {}),
        entry(7, 'interview.scored', {'i1_score': 90, 'i2_score': 92}),
        entry(10, 'readiness.requested', {}),
        entry(11, 'jobs.requested', {}),
        entry(12, 'jobs.dispatch.requested', {}),
    ]


def learning_path():
    return happy_path()[:3] + [
        entry(4, 'jd.scored', {'a1_score': 62, 'a2_score': 68}),
        entry(5, 'learning.requested', {'track': 'A'}),
        entry(9, 'learning.status.requested', {}),
        entry(9, 'learning.completed', {'plan_id': IDS['plan'], 'quiz_passed': True}),
        entry(8, 'learning.requested', {'track': 'B'}, label='Separate LEARNING_B scenario only'),
        entry(13, 'reminder.requested', {}),
        entry(14, 'workflow.failed', {'workflow_id': 'synthetic-workflow',
              'code': 'EXECUTION_FAILED', 'source': 'fixture'}, False),
    ]


def generate():
    folder = ROOT / 'fixtures'
    folder.mkdir(exist_ok=True)
    documents = {
        'happy-path.json': happy_path(),
        'learning-and-failure.json': learning_path(),
        'prerequisites.json': {
            'synthetic_ids': IDS,
            'requirements': [
                'Create candidate with candidate_id before WF-01; no PII is supplied here.',
                'Create active role with role_id, role skills, and JD definitions seq 1 and 2.',
                'Definitions jd1 and jd2 must reference this role; populate question banks.',
                'Provide learning modules for tracks A/B, thresholds and interview catalogue.',
                'Replace journey_id with WF-01 response journey_id (or id) before sending.',
                'Learning completion needs real generated plan_id, progress and cooloff eligibility.',
                'Track B entry is independent: requires failed interview, not the track A path.',
                'Backend data contracts must be checked before sending; offline fixtures do not seed DB.',
                'Jobs/dispatch/reminders may be blocked or pending, never evidence of delivery.',
            ]},
    }
    for name, document in documents.items():
        (folder / name).write_text(json.dumps(document, indent=2) + '\n', encoding='utf-8')
    return documents


if __name__ == '__main__':
    generate()
