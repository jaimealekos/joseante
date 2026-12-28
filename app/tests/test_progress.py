"""Pruebas del módulo progress."""

import math

import pytest
from dataclasses import FrozenInstanceError

from joseante.progress import (
    StageProgress,
    clamp_fraction,
    fraction_from_percent,
)


def test_fraction_from_percent_limits():
    assert fraction_from_percent(0.0) == 0.0
    assert fraction_from_percent(100.0) == 1.0


def test_fraction_from_percent_midpoint():
    assert fraction_from_percent(12.5) == 0.125


def test_fraction_from_percent_accepts_int():
    assert fraction_from_percent(50) == 0.5


def test_fraction_from_percent_rejects_non_numeric():
    with pytest.raises(TypeError):
        fraction_from_percent("50")


def test_clamp_fraction_out_of_range():
    assert clamp_fraction(-3.0) == 0.0
    assert clamp_fraction(4.2) == 1.0


def test_clamp_fraction_in_range():
    assert clamp_fraction(0.4) == 0.4


def test_clamp_fraction_boundaries():
    assert clamp_fraction(0.0) == 0.0
    assert clamp_fraction(1.0) == 1.0


def test_stage_progress_defaults():
    progress = StageProgress(0.5)
    assert progress.fraction == 0.5
    assert progress.speed == 0.0
    assert progress.eta == math.inf
    assert progress.message == ""


def test_stage_progress_is_frozen():
    progress = StageProgress(0.5)
    with pytest.raises(FrozenInstanceError):
        progress.fraction = 0.9


def test_stage_progress_equality():
    assert StageProgress(0.5) == StageProgress(0.5)
