"""How states read in the home context."""

from homeassistant.core import State

from custom_components.better_assist.context import describe_state


def test_a_scene_never_reads_as_active() -> None:
    for value in ("unknown", "2026-12-07T20:00:00+00:00"):
        assert describe_state(State("scene.filmabend", value), "full") == "activatable"
    assert describe_state(State("scene.filmabend", "unavailable"), "full") == "unavailable"


def test_an_update_says_what_off_means() -> None:
    attrs = {"installed_version": "2026.12.1", "latest_version": "2026.12.1"}
    assert describe_state(State("update.core", "off", attrs), "full") == "up to date (2026.12.1)"
    newer = {**attrs, "latest_version": "2026.12.2"}
    assert (
        describe_state(State("update.core", "on", newer), "full")
        == "update available 2026.12.1 → 2026.12.2"
    )
    assert describe_state(State("update.core", "on", newer), "coarse") == "update available"
