"""Source-reconciled, scoped analytics and graphical PDF/XLSX exports."""

from collections import Counter
from dataclasses import fields
from io import BytesIO
from statistics import median
from xml.sax.saxutils import escape
import sqlalchemy as sa
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.chart import BarChart, Reference
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle
from reportlab.graphics.shapes import Drawing, Rect, String
from backend.app.rules import RulesConfig, readiness
from db import schema_v1 as t


def conditions(
    institution_id=None, batch_id=None, role_id=None, branch=None, candidate_id=None
):
    return [
        column == value
        for column, value in (
            (t.batch.c.institution_id, institution_id),
            (t.batch.c.id, batch_id),
            (t.journey.c.target_role_id, role_id),
            (t.batch.c.branch, branch),
            (t.candidate.c.id, candidate_id),
        )
        if value is not None
    ]


def cohort(
    db, institution_id=None, batch_id=None, role_id=None, branch=None, candidate_id=None
):
    filters = conditions(institution_id, batch_id, role_id, branch, candidate_id)
    filters.append(t.candidate.c.name != "Erased candidate")
    stages = (
        sa.select(
            t.stage_attempt.c.journey_id,
            t.stage_attempt.c.stage,
            t.stage_attempt.c.avg_score,
            sa.func.row_number()
            .over(
                partition_by=(t.stage_attempt.c.journey_id, t.stage_attempt.c.stage),
                order_by=t.stage_attempt.c.cycle_no.desc(),
            )
            .label("position"),
        )
        .where(t.stage_attempt.c.avg_score.is_not(None))
        .subquery()
    )
    pivot = sa.select(
        stages.c.journey_id,
        sa.func.max(sa.case((stages.c.stage == "JD", stages.c.avg_score))).label("jd"),
        sa.func.max(sa.case((stages.c.stage == "INTERVIEW", stages.c.avg_score))).label(
            "interview"
        ),
    )
    pivot = pivot.where(stages.c.position == 1).group_by(stages.c.journey_id).subquery()
    psych = sa.select(t.psychometric_result.c.fit_score).where(
        t.psychometric_result.c.candidate_id == t.candidate.c.id
    )
    psych = (
        psych.order_by(
            t.psychometric_result.c.taken_at.desc(),
            t.psychometric_result.c.created_at.desc(),
        )
        .limit(1)
        .correlate(t.candidate)
        .scalar_subquery()
    )
    first_fit = (
        sa.select(sa.func.min(t.event_log.c.created_at))
        .where(
            t.event_log.c.journey_id == t.journey.c.id,
            t.event_log.c.event_type == "state.transitioned",
            t.event_log.c.payload["to"].as_string() == "ROLE_FIT",
        )
        .correlate(t.journey)
        .scalar_subquery()
    )
    legacy_fit = (
        sa.select(sa.func.min(t.stage_attempt.c.closed_at))
        .where(
            t.stage_attempt.c.journey_id == t.journey.c.id,
            t.stage_attempt.c.stage == "INTERVIEW",
            t.stage_attempt.c.decision == "ROLE_FIT",
        )
        .correlate(t.journey)
        .scalar_subquery()
    )
    query = sa.select(
        t.journey,
        t.candidate.c.name.label("candidate_name"),
        t.batch.c.id.label("batch_id"),
        t.batch.c.name.label("batch"),
        t.batch.c.branch,
        t.role.c.name.label("role"),
        pivot.c.jd,
        pivot.c.interview,
        psych.label("psych"),
        sa.func.coalesce(first_fit, legacy_fit).label("first_fit_at"),
    )
    query = query.select_from(
        t.journey.join(t.candidate)
        .join(t.batch)
        .outerjoin(t.role)
        .outerjoin(pivot, pivot.c.journey_id == t.journey.c.id)
    ).where(*filters)
    configs = {
        r["role_id"]: RulesConfig(**{f.name: r[f.name] for f in fields(RulesConfig)})
        for r in db.execute(sa.select(t.config_threshold)).mappings()
    }
    from db.schema_v9 import review

    holds = set(
        db.execute(
            sa.select(review.c.journey_id).where(review.c.status == "pending")
        ).scalars()
    )
    rows = []
    days = []
    for row in db.execute(query.order_by(t.journey.c.id)).mappings():
        cfg = configs.get(row["target_role_id"], configs.get(None, RulesConfig()))
        ready = row["state"] in ("ROLE_FIT", "JOB_MATCHING") and row["id"] not in holds
        score = readiness(
            row["psych"], row["jd"], row["interview"], cfg, role_fit=ready
        )
        if ready and row["first_fit_at"]:
            days.append(
                max(
                    0, (row["first_fit_at"] - row["created_at"]).total_seconds() / 86400
                )
            )
        rows.append(
            dict(
                journey_id=str(row["id"]),
                candidate_reference=str(row["candidate_id"]),
                # Staff see their own institution's students by name (scope() limits
                # TPO/mentor queries to their institution); email stays out.
                candidate_name=row["candidate_name"],
                batch_id=str(row["batch_id"]),
                role_id=str(row["target_role_id"]) if row["target_role_id"] else None,
                batch=row["batch"],
                branch=row["branch"],
                role=row["role"],
                state="SCORE_REVIEW" if row["id"] in holds else row["state"],
                jd=float(row["jd"]) if row["jd"] is not None else None,
                interview=(
                    float(row["interview"]) if row["interview"] is not None else None
                ),
                **score,
            )
        )
    counts = Counter(r["state"] for r in rows)
    bands = Counter(r["band"] for r in rows)
    cohort_ids = (
        sa.select(t.journey.c.id)
        .select_from(t.journey.join(t.candidate).join(t.batch))
        .where(*filters)
    )
    # The mart derives measured skill gaps, learning gains and engagement without PII.
    latest_jd = (
        sa.select(
            t.stage_attempt.c.id,
            t.stage_attempt.c.journey_id,
            sa.func.row_number()
            .over(
                partition_by=t.stage_attempt.c.journey_id,
                order_by=t.stage_attempt.c.cycle_no.desc(),
            )
            .label("n"),
        )
        .where(
            t.stage_attempt.c.stage == "JD",
            t.stage_attempt.c.journey_id.in_(cohort_ids),
        )
        .subquery()
    )
    observed = sa.select(
        latest_jd.c.journey_id,
        t.skill_score.c.skill_id,
        sa.func.avg(100 * t.skill_score.c.score / t.skill_score.c.max_score).label(
            "score"
        ),
    )
    observed = observed.select_from(
        t.skill_score.join(t.assessment_attempt).join(
            latest_jd, latest_jd.c.id == t.assessment_attempt.c.stage_attempt_id
        )
    )
    observed = (
        observed.where(latest_jd.c.n == 1)
        .group_by(latest_jd.c.journey_id, t.skill_score.c.skill_id)
        .subquery()
    )
    required = (
        sa.select(t.journey.c.id.label("journey_id"), t.role_skill.c.skill_id)
        .join(t.role_skill, t.role_skill.c.role_id == t.journey.c.target_role_id)
        .where(t.journey.c.id.in_(cohort_ids))
    )
    coverage = required.union(
        sa.select(observed.c.journey_id, observed.c.skill_id)
    ).subquery()
    gaps = (
        db.execute(
            sa.select(
                t.skill.c.name,
                sa.func.avg(observed.c.score).label("score"),
                sa.func.count(observed.c.score).label("measured"),
            )
            .select_from(
                coverage.join(t.skill, t.skill.c.id == coverage.c.skill_id).outerjoin(
                    observed,
                    sa.and_(
                        observed.c.journey_id == coverage.c.journey_id,
                        observed.c.skill_id == coverage.c.skill_id,
                    ),
                )
            )
            .group_by(t.skill.c.name)
            .order_by(t.skill.c.name)
        )
        .mappings()
        .all()
    )
    mart = sa.table(
        "vw_learning_effectiveness",
        *[
            sa.column(k)
            for k in (
                "journey_id",
                "track",
                "completed_hours",
                "score_gain",
                "gain_per_hour",
            )
        ],
    )
    learning = (
        db.execute(
            sa.select(
                mart.c.track,
                sa.func.count().label("plans"),
                sa.func.avg(mart.c.completed_hours).label("completed_hours"),
                sa.func.avg(mart.c.score_gain).label("score_gain"),
                sa.func.avg(mart.c.gain_per_hour).label("gain_per_hour"),
            )
            .where(mart.c.journey_id.in_(cohort_ids))
            .group_by(mart.c.track)
        )
        .mappings()
        .all()
    )
    jobs = (
        db.execute(
            sa.select(
                t.job_delivery.c.channel,
                sa.func.count().label("sent"),
                sa.func.sum(
                    sa.case((t.job_delivery.c.opened_at.is_not(None), 1), else_=0)
                ).label("opened"),
                sa.func.sum(
                    sa.case((t.job_delivery.c.clicked_at.is_not(None), 1), else_=0)
                ).label("clicked"),
                sa.func.sum(
                    sa.case((t.job_delivery.c.applied.is_(True), 1), else_=0)
                ).label("applied"),
            )
            .select_from(
                t.job_delivery.join(t.job_match).join(
                    t.journey, t.journey.c.candidate_id == t.job_match.c.candidate_id
                )
            )
            .where(
                t.journey.c.id.in_(cohort_ids), t.job_delivery.c.sent_at.is_not(None)
            )
            .group_by(t.job_delivery.c.channel)
        )
        .mappings()
        .all()
    )
    return dict(
        summary=dict(
            candidates=len(rows),
            job_ready=sum(counts[s] for s in ("ROLE_FIT", "JOB_MATCHING")),
            average_ri=round(sum(r["ri"] for r in rows) / len(rows), 2) if rows else 0,
            median_days_to_fit=round(median(days), 1) if days else None,
            at_risk=counts["MENTOR_FLAG"] + counts["SCORE_REVIEW"],
        ),
        funnel=[dict(stage=s, count=counts[s]) for s in (*t.STATES, "SCORE_REVIEW")],
        readiness=[dict(band=k, count=v) for k, v in bands.items()],
        skill_gaps=[
            dict(
                skill=r["name"],
                score=round(float(r["score"]), 2) if r["score"] is not None else None,
                gap=(
                    round(max(0, 90 - float(r["score"])), 2)
                    if r["score"] is not None
                    else None
                ),
                measured_candidates=r["measured"],
            )
            for r in gaps
        ],
        learning=[
            {
                k: float(v) if v is not None else None
                for k, v in r.items()
                if k != "track"
            }
            | {"track": r["track"]}
            for r in learning
        ],
        jobs=[dict(r) for r in jobs],
        candidates=rows,
    )


def export_xlsx(data):
    wb = Workbook()
    wb.remove(wb.active)
    sections = {
        "Summary": [data["summary"]],
        "Funnel": data["funnel"],
        "Readiness": data["readiness"],
        "Skill gaps": data["skill_gaps"],
        "Learning": data["learning"],
        "Jobs": data["jobs"],
        "Candidates": data["candidates"],
    }
    for name, rows in sections.items():
        ws = wb.create_sheet(name)
        headers = list(rows[0]) if rows else ["No data"]
        ws.append(headers)
        for row in rows:
            values = []
            for key in headers:
                value = row.get(key)
                if isinstance(value, str) and value.startswith(("=", "+", "-", "@")):
                    value = "'" + value
                values.append(value)
            ws.append(values)
        for cell in ws[1]:
            cell.font = Font(color="FFFFFF", bold=True)
            cell.fill = PatternFill("solid", fgColor="19345C")
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
        for column in ws.columns:
            ws.column_dimensions[column[0].column_letter].width = min(
                40, max(14, len(str(column[0].value)) + 3)
            )
    ws = wb["Readiness"]
    if ws.max_row > 1:
        chart = BarChart()
        chart.title = "Readiness distribution"
        chart.add_data(
            Reference(ws, min_col=2, min_row=1, max_row=ws.max_row),
            titles_from_data=True,
        )
        chart.set_categories(Reference(ws, min_col=1, min_row=2, max_row=ws.max_row))
        ws.add_chart(chart, "E2")
    output = BytesIO()
    wb.save(output)
    return output.getvalue()


def export_pdf(data, title="Job Readiness — Cohort report"):
    output = BytesIO()
    doc = SimpleDocTemplate(
        output, rightMargin=38, leftMargin=38, topMargin=35, bottomMargin=35
    )
    styles = getSampleStyleSheet()
    story = [Paragraph(escape(title), styles["Title"]), Spacer(1, 14)]
    summary = data["summary"]
    story.append(
        Paragraph(
            escape(
                f"Candidates: {summary['candidates']}   |   Job Ready: {summary['job_ready']}   |   Average RI: {summary['average_ri']}"
            ),
            styles["Heading2"],
        )
    )
    chart = Drawing(500, 170)
    maximum = max([r["count"] for r in data["funnel"]] + [1])
    for i, row in enumerate(data["funnel"]):
        x = 10 + i * (480 / max(1, len(data["funnel"])))
        height = 110 * row["count"] / maximum
        chart.add(
            Rect(
                x,
                35,
                30,
                height,
                fillColor=colors.HexColor("#5689D4"),
                strokeColor=None,
            )
        )
        chart.add(
            String(x, 20, row["stage"].replace("ASSESSMENT", "TEST")[:8], fontSize=6)
        )
        chart.add(String(x, 40 + height, str(row["count"]), fontSize=8))
    story.extend([chart, Paragraph("Readiness and measured gaps", styles["Heading2"])])
    for heading, records in (
        ("Readiness", data["readiness"]),
        ("Skill gaps", data["skill_gaps"]),
        ("Learning effectiveness", data["learning"]),
        ("Job engagement", data["jobs"]),
    ):
        story.append(Paragraph(heading, styles["Heading3"]))
        if not records:
            story.append(Paragraph("No completed data yet.", styles["BodyText"]))
            continue
        keys = list(records[0])
        values = [[k.replace("_", " ").title() for k in keys]]
        values += [
            [
                Paragraph(
                    escape(str(r.get(k) if r.get(k) is not None else "—")),
                    styles["BodyText"],
                )
                for k in keys
            ]
            for r in records
        ]
        table = Table(
            values, colWidths=[500 / len(keys)] * len(keys), repeatRows=1, hAlign="LEFT"
        )
        table.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#19345C")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#D2DCEB")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                ]
            )
        )
        story.extend([table, Spacer(1, 9)])
    story.append(
        Paragraph(
            "Names, emails and phone numbers are excluded from cohort exports. Blank measures indicate insufficient completed evidence.",
            styles["BodyText"],
        )
    )
    doc.build(story)
    return output.getvalue()
