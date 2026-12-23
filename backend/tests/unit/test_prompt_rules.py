"""The AI instructions keep the two rules that fix weak results from vague prompts."""

from app.services.generation.requirement_extractor import SYSTEM
from app.services.modification.change_planner import PLANNER_SYSTEM


def test_about_text_describes_the_app_instead_of_open_questions() -> None:
    assert '"About this app"' in SYSTEM and '"will be clarified"' in SYSTEM


def test_vague_design_requests_get_a_visible_improvement() -> None:
    assert '"make it look better"' in PLANNER_SYSTEM and "visible but contained" in PLANNER_SYSTEM
    assert "keep the features" in PLANNER_SYSTEM
