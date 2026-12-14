# Job Readiness Journey

Candidate readiness assessments, role recommendations, targeted learning,
AI interview feedback and job matching, with a Python/FastAPI backend,
PostgreSQL event worker and browser workspaces.

- Candidate workspace: `/`
- Administrator console: `/admin`
- API reference: `/docs`
- [Deployment and integration provision](docs/journey-delivery.md)
- [Event operations and recovery](docs/event-platform.md)
- [Delivery status](PLAN.md)

## Run locally

Copy `.env.example` to `.env` and supply independent local credentials. The
administrator token and provider secrets remain server-side; do not put them
in application source or browser storage.

```sh
make config
docker compose --env-file .env -f infra/compose.yaml build backend event-worker job-source-worker
make migrate
make up
```

Apply migration **0008** before starting API traffic or workers. Open
`http://localhost:8000/admin` to configure the institution, candidate accounts,
roles, question banks, learning catalogue and LLM policy. Production assessment
content is configured by administrators; synthetic test fixtures are not seeded
as production questions.

External providers are optional integration points at this stage. Approved
assessment/interview/LMS gateways can use signed callbacks and assignment
polling; licensed job gateways can push or expose the normalized feed contract.
No live portal, LMS or messaging provider is connected by default.

## Development checks

Python 3.12:

```sh
python -m pip install -r requirements.txt
python -m pytest -q
```

Static frontend tooling (Node 24+):

```sh
npm ci
npm run lint
npm run format:check
```

The mounted-application acceptance tests exercise JD and interview failures,
learning/retry loops, Role Fit and ten in-app job links with an offline AI
provider. Live PostgreSQL, production providers and deployment acceptance are
separate from local tests.
