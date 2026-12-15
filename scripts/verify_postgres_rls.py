"""Verify installed RLS as the actual application role; all fixtures roll back.

Run after migration 0009: python -m scripts.verify_postgres_rls
DATABASE_URL must use PostgreSQL 15+ with NOSUPERUSER NOBYPASSRLS credentials.
"""

import os
from uuid import uuid4
import sqlalchemy as sa
from sqlalchemy.orm import sessionmaker
from backend.governance.access import using
from db import schema_v1 as t


def verify(engine):
    assert engine.dialect.name == "postgresql", "A PostgreSQL deployment is required"
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            role = connection.execute(
                sa.text(
                    "SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname=current_user"
                )
            ).one()
            assert not any(
                role
            ), "Use the real NOSUPERUSER NOBYPASSRLS application role"
            secured = connection.scalar(
                sa.text(
                    "SELECT relrowsecurity AND relforcerowsecurity FROM pg_class WHERE oid='candidate'::regclass"
                )
            )
            assert secured, "Migration 0009 policies must be applied"
            factory = sessionmaker(
                bind=connection, join_transaction_mode="create_savepoint"
            )
            institutions = [uuid4(), uuid4()]
            batches = [uuid4(), uuid4()]
            candidates = [uuid4(), uuid4()]
            with using({"role": "service"}), factory.begin() as db:
                for i in range(2):
                    db.execute(
                        t.institution.insert().values(
                            id=institutions[i], name="Synthetic RLS verification"
                        )
                    )
                    db.execute(
                        t.batch.insert().values(
                            id=batches[i],
                            institution_id=institutions[i],
                            name="Verification",
                        )
                    )
                    db.execute(
                        t.candidate.insert().values(
                            id=candidates[i],
                            batch_id=batches[i],
                            name="Synthetic candidate",
                        )
                    )
                    db.execute(
                        t.journey.insert().values(
                            candidate_id=candidates[i], state="REGISTERED"
                        )
                    )
            for i in range(2):
                for context in (
                    {"role": "candidate", "candidate_id": candidates[i]},
                    {"role": "tpo", "institution_id": institutions[i]},
                ):
                    with using(context), factory() as db:
                        visible = set(
                            db.scalars(
                                sa.select(t.candidate.c.id).where(
                                    t.candidate.c.id.in_(candidates)
                                )
                            )
                        )
                        assert visible == {candidates[i]}, "Cross-tenant candidate read"
                        visible = set(
                            db.scalars(
                                sa.select(t.journey.c.candidate_id).where(
                                    t.journey.c.candidate_id.in_(candidates)
                                )
                            )
                        )
                        assert visible == {candidates[i]}, "Cross-tenant journey read"
                        changed = db.execute(
                            t.candidate.update()
                            .where(t.candidate.c.id == candidates[1 - i])
                            .values(name="Should not change")
                        )
                        assert changed.rowcount == 0, "Cross-tenant write"
            with using({"role": "anonymous"}), factory() as db:
                assert (
                    db.scalar(
                        sa.select(sa.func.count())
                        .select_from(t.candidate)
                        .where(t.candidate.c.id.in_(candidates))
                    )
                    == 0
                )
            with using({"role": "service"}), factory() as db:
                assert (
                    db.scalar(
                        sa.select(sa.func.count())
                        .select_from(t.candidate)
                        .where(t.candidate.c.id.in_(candidates))
                    )
                    == 2
                )
        finally:
            transaction.rollback()


if __name__ == "__main__":
    engine = sa.create_engine(os.environ["DATABASE_URL"])
    try:
        verify(engine)
        print(
            "Candidate, institution, anonymous and worker scopes verified; fixtures rolled back."
        )
    finally:
        engine.dispose()
