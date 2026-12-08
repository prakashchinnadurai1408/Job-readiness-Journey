"""Synthetic contract fixtures, not database seed data or delivery claims."""
import json
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

ROOT = Path(__file__).resolve().parent
IDS = {name: str(uuid5(NAMESPACE_URL, 'journey-fixture/' + name))
       for name in ('candidate', 'journey', 'role', 'jd1', 'jd2', 'plan',
                    'jd_attempt', 'interview_attempt', 'plan_item')}


def entry(number, event, data, journey=True, label=None):
    return {'workflow': f'WF-{number:02d}', 'label': label or event,
            'envelope': {'event': event, 'journey_id': IDS['journey'] if journey else None,
                         'data': data}}


def happy_path():
    return [
        entry(1, 'candidate.registered', {'candidate_id': IDS['candidate']}, False),
        entry(2, 'psychometric.submitted', {
            'traits': {'conscientiousness': 88}, 'aptitude': {'numerical': 91},
            'interests': {'software': 94}, 'fit_score': 92}),
        entry(3, 'role.selected', {'role_id': IDS['role']}),
        entry(4, 'jd.scored', {'stage_attempt_id': IDS['jd_attempt'],
              'seq': 1, 'score': 94, 'jd_def_id': IDS['jd1']}),
        entry(4, 'jd.scored', {'stage_attempt_id': IDS['jd_attempt'],
              'seq': 2, 'score': 96, 'jd_def_id': IDS['jd2']}),
        entry(6, 'interview.assign', {}),
        entry(7, 'interview.scored', {'stage_attempt_id': IDS['interview_attempt'],
              'seq': 1, 'score': 90, 'scenario_id': 'synthetic-scenario-1'}),
        entry(7, 'interview.scored', {'stage_attempt_id': IDS['interview_attempt'],
              'seq': 2, 'score': 92, 'scenario_id': 'synthetic-scenario-2'}),
        entry(10, 'readiness.requested', {}),
        entry(11, 'jobs.requested', {}),
        entry(12, 'dispatch.requested', {}),
    ]


def learning_path():
    return happy_path()[:3] + [
        entry(4, 'jd.scored', {'stage_attempt_id': IDS['jd_attempt'],
              'seq': 1, 'score': 62, 'jd_def_id': IDS['jd1']}),
        entry(4, 'jd.scored', {'stage_attempt_id': IDS['jd_attempt'],
              'seq': 2, 'score': 68, 'jd_def_id': IDS['jd2']}),
        entry(5, 'learning.assign', {}),
        entry(9, 'learning.completed', {'plan_id': IDS['plan'], 'progress': [
              {'item_id': IDS['plan_item'], 'progress_pct': 100}], 'quiz_passed': True}),
        entry(9, 'retry.requested', {'plan_id': IDS['plan']}),
        entry(8, 'learning.assign', {}, label='Separate LEARNING_B scenario only'),
        entry(13, 'nudge.requested', {}),
        entry(14, 'workflow.failed', {}, False),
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
                'Replace journey_id with WF-01 response journey_id before sending.',
                  'Replace stage_attempt_id with WF-03/WF-06 response ID for both scores.',
                  'Replace plan item IDs with actual generated learning_plan_item IDs.',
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
