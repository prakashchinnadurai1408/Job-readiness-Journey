"""PluginLive portal records: institute mapping, settings overrides, candidate lookup and interests."""

from dataclasses import fields

import sqlalchemy as sa

from backend.app import rules
from backend.governance.crypto import email_lookup, enabled
from db import schema_v1 as t
from db.schema_v9 import vault
from db.schema_v10 import portal_candidate, portal_institution

# RIASEC interest areas (O*NET Interest Profiler names) a student may pick when starting.
INTERESTS = ("Realistic", "Investigative", "Artistic", "Social", "Enterprising", "Conventional")
OVERRIDES = ("jd_pass", "int_pass", "max_cycles", "cooloff_days")
PORTAL_BATCH = "PluginLive"


def candidate_by_email(db, email):
    """Candidate id for a normalised email, through the private vault when encryption is on."""
    email = email.strip().lower()
    if enabled():
        return db.scalar(sa.select(vault.c.candidate_id).where(vault.c.email_digest == email_lookup(email)))
    return db.scalar(sa.select(t.candidate.c.id).where(sa.func.lower(t.candidate.c.email) == email))


def institution_row(db, external_ref):
    return db.execute(
        sa.select(portal_institution).where(portal_institution.c.external_ref == external_ref)
    ).mappings().first()


def ensure_institution(db, external_ref, name):
    """Institution + its "PluginLive" batch for a PluginLive institute id (idempotent)."""
    if db.get_bind().dialect.name == "postgresql":
        # A college's first bulk enrol sends many students at once; without this lock each one inserted the
        # institution and all but one failed on the unique key. Held until this transaction ends.
        db.execute(sa.text("SELECT pg_advisory_xact_lock(hashtext(:key))"), {"key": f"portal_institution:{external_ref}"})
    row = institution_row(db, external_ref)
    if row:
        institution_id = row["institution_id"]
    else:
        # Re-use an institution enrolled earlier by name (DEV/UAT enrol script), else create one.
        name = name.strip()
        institution_id = db.scalar(sa.select(t.institution.c.id)
                                   .where(sa.func.lower(sa.func.trim(t.institution.c.name)) == name.lower()).limit(1))
        if institution_id is None:
            institution_id = db.scalar(sa.insert(t.institution).values(name=name).returning(t.institution.c.id))
        db.execute(sa.insert(portal_institution).values(institution_id=institution_id, external_ref=external_ref,
                                                        audience={}, updated_at=t.now()))
    batch_id = db.scalar(sa.select(t.batch.c.id).where(
        t.batch.c.institution_id == institution_id, t.batch.c.name == PORTAL_BATCH).limit(1))
    if batch_id is None:
        batch_id = db.scalar(sa.insert(t.batch).values(institution_id=institution_id, name=PORTAL_BATCH)
                             .returning(t.batch.c.id))
    return institution_id, batch_id


def global_config(db, role_id=None):
    """config_threshold for the role, else the global row, else the code defaults."""
    row = db.execute(
        sa.select(t.config_threshold)
        .where(sa.or_(t.config_threshold.c.role_id == role_id, t.config_threshold.c.role_id.is_(None)))
        .order_by(t.config_threshold.c.role_id.is_(None))
    ).mappings().first()
    cfg = rules.RulesConfig()
    return rules.RulesConfig(**{f.name: row[f.name] for f in fields(cfg)}) if row else cfg


def overrides_for_candidate(db, candidate_id):
    """Institute score overrides that apply to this candidate (only the ones that are set)."""
    row = db.execute(
        sa.select(*[portal_institution.c[name] for name in OVERRIDES])
        .select_from(portal_institution.join(t.batch, t.batch.c.institution_id == portal_institution.c.institution_id)
                     .join(t.candidate, t.candidate.c.batch_id == t.batch.c.id))
        .where(t.candidate.c.id == candidate_id)
    ).mappings().first()
    return {k: v for k, v in (row or {}).items() if v is not None}


def stored_interests(db, candidate_id):
    value = db.scalar(sa.select(portal_candidate.c.interests).where(portal_candidate.c.candidate_id == candidate_id))
    return [i for i in (value or []) if i in INTERESTS]
