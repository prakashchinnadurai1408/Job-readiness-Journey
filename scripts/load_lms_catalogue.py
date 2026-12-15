"""Load LMS V1 modules into the journey learning catalogue (idempotent).

usage: python scripts/load_lms_catalogue.py <mapping.json> [--apply]

mapping.json: [{"role": <journey role name>, "skill_id": <journey skill UUID>, "title": ...,
"lms_module_id": <LMS V1 module UUID>, "hours": <LMS V1 learning hours>, "level": ..., "track":
"A"|"B"|"BOTH"}]. Each becomes a learning_module whose content_url is
<LMS_V1_APP_URL>/modules/<lms_module_id>; rows already present (same role + URL) are skipped.
Env: JOURNEY_API (e.g. http://127.0.0.1:8101), ADMIN_API_TOKEN, LMS_V1_APP_URL.
Without --apply it only prints what it would add and the catalogue hours per role.
"""

import json
import os
import sys
from collections import defaultdict

import httpx


def main(path, apply):
    api = httpx.Client(
        base_url=os.environ["JOURNEY_API"],
        headers={"Authorization": "Bearer " + os.environ["ADMIN_API_TOKEN"]},
        timeout=30,
    )
    base = os.environ["LMS_V1_APP_URL"].rstrip("/")
    catalogue = api.get("/admin/journey/catalogue")
    catalogue.raise_for_status()
    current = catalogue.json()
    roles = {r["name"]: r["id"] for r in current["roles"]}
    skills = {s["id"] for s in current["skills"]}
    existing = {(m["role_id"], m["content_url"]) for m in current["modules"]}
    hours, added = defaultdict(float), 0
    for row in json.load(open(path)):
        role_id = roles.get(row["role"])
        if role_id is None or row["skill_id"] not in skills:
            sys.exit(f"Unknown role or skill for {row['title']!r}")
        url = f"{base}/modules/{row['lms_module_id']}"
        hours[row["role"]] += float(row["hours"])
        if (role_id, url) in existing:
            continue
        body = dict(role_id=role_id, skill_id=row["skill_id"], title=row["title"][:255], hours=row["hours"],
                    level=row.get("level", "Foundation"), content_url=url, track=row.get("track", "BOTH"))
        if apply:
            response = api.post("/admin/journey/modules", json=body)
            if response.status_code not in (200, 201):
                sys.exit(f"{row['title']!r}: {response.status_code} {response.text[:200]}")
        added += 1
    for role, total in sorted(hours.items()):
        print(f"{role}: {total:.1f} h in LMS V1")
    print(f"{'added' if apply else 'would add'} {added} module(s)")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    main(sys.argv[1], "--apply" in sys.argv[2:])
