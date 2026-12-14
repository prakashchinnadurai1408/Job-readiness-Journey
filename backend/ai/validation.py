"""Context-dependent checks beyond the strict JSON output contracts."""

import math
import re


def normalized(text: str) -> str:
    return re.sub(r"\W+", " ", text.casefold()).strip()


def validate_output(prompt_id: str, output: dict, data: dict) -> None:
    if prompt_id in ("P1", "P6"):
        collection, key, score = (
            ("roles", "role_id", "fit_pct")
            if prompt_id == "P1"
            else ("jobs", "job_id", "score")
        )
        rows = output[collection]
        ids = [row[key] for row in rows]
        allowed = {row[key] for row in data[collection]}
        expected = 3 if prompt_id == "P1" else min(10, len(allowed))
        if len(ids) != expected or len(set(ids)) != len(ids) or not set(ids) <= allowed:
            raise ValueError("Output must use distinct supplied catalogue IDs")
        scores = [row[score] for row in rows]
        if scores != sorted(scores, reverse=True):
            raise ValueError("Results must be ranked by descending score")
        if prompt_id == "P1":
            calculated = {r["role_id"]: r.get("computed_fit") for r in data["roles"]}
            if any(
                calculated[r["role_id"]] is not None
                and not math.isclose(
                    r["fit_pct"], calculated[r["role_id"]], abs_tol=0.01
                )
                for r in rows
            ):
                raise ValueError(
                    "Role percentages must preserve configured trait-matrix scores"
                )
    elif prompt_id == "P2":
        modules = {m["module_id"]: m for m in data["modules"]}
        items = output["plan"]
        ids = [item["module_id"] for item in items]
        if len(set(ids)) != len(ids) or not set(ids) <= modules.keys():
            raise ValueError("Plan must use distinct supplied modules")
        if any(
            not math.isclose(item["hours"], modules[item["module_id"]]["hours"])
            for item in items
        ):
            raise ValueError("Plan hours must match catalogue hours")
        total = sum(item["hours"] for item in items)
        if not math.isclose(total, output["total_hours"], abs_tol=1e-6):
            raise ValueError("Plan total must equal item hours")
        if (
            not data["target_hours"] * 0.9 - 1e-6
            <= total
            <= data["target_hours"] * 1.1 + 1e-6
        ):
            raise ValueError("Plan hours must be within ten percent of target")
        scores = [data["skill_scores"][modules[key]["skill_id"]] for key in ids]
        weeks = [item["week"] for item in items]
        if scores != sorted(scores) or weeks != sorted(weeks):
            raise ValueError(
                "Plan must prioritize weakest skills in chronological order"
            )
    elif prompt_id == "P3":
        questions = [normalized(q["question"]) for q in output["questions"]]
        previous = {normalized(q) for q in data["previous_questions"]}
        if len(set(questions)) != 8 or any(not q or q in previous for q in questions):
            raise ValueError("Questions must be distinct and not previously used")
    elif prompt_id == "P4":
        weights = {
            "knowledge": 0.30,
            "problem_solving": 0.25,
            "communication": 0.20,
            "STAR": 0.15,
            "presence": 0.10,
        }
        overall = sum(
            output[name]["score"] * weight for name, weight in weights.items()
        )
        if not math.isclose(output["overall"], overall, abs_tol=0.01):
            raise ValueError("Overall score must match weighted rubric")
        if any(
            quote not in data["transcript"]
            for name in weights
            for quote in output[name]["evidence"]
        ):
            raise ValueError("Evidence must be verbatim transcript quotes")
