"""Regression coverage for service syntax and class-level method placement."""


def test_service_import_and_method_placement():
    from backend.app.services import JourneyService, get_journey_service

    for name in (
        "resolve_mentor_flag", "create_candidate", "get_candidate",
        "list_candidates", "update_candidate", "delete_candidate",
        "create_role", "get_skill", "create_institution", "create_batch",
        "add_role_skill", "get_funnel_metrics", "get_score_trends",
        "_get_journey",
    ):
        assert callable(getattr(JourneyService, name))
    assert isinstance(get_journey_service(None), JourneyService)
