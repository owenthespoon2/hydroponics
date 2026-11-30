import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import live_view  # noqa: E402

REAL = "28-000000000005"
GHOST = "28-000000000001"  # sorts before the real one


@pytest.fixture
def probes(monkeypatch):
    found = {}
    monkeypatch.setattr(live_view, "control_probe", None)
    monkeypatch.setattr(live_view, "read_probes", lambda: dict(found))
    return found


def test_ghost_probe_never_takes_over(probes):
    probes[REAL] = 16.4
    assert live_view.control_temp() == 16.4
    probes[GHOST] = 5.0
    assert live_view.control_temp() == 16.4
    del probes[REAL]
    assert live_view.control_temp() is None


def test_several_unpinned_probes_give_no_reading(probes):
    probes.update({REAL: 16.4, GHOST: 5.0})
    assert live_view.control_temp() is None


def test_ghost_without_a_reading_is_not_pinned(probes):
    probes[GHOST] = None
    assert live_view.control_temp() is None
    assert live_view.control_probe is None


def test_chosen_probe(probes, monkeypatch):
    monkeypatch.setattr(live_view, "control_probe", REAL)
    probes.update({REAL: 16.4, GHOST: 5.0})
    assert live_view.control_temp() == 16.4
