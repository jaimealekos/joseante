"""Pruebas del temporizador de espera de Soulseek."""

import pytest

from joseante.slsk_batch import POLL_SECONDS, StallTimer, stall_message
from joseante.trackmatch import SOURCE_SOULSEEK, Candidate


def candidate(name="par"):
    return Candidate(
        source=SOURCE_SOULSEEK,
        url=f"slsk://{name}/uno",
        title="uno",
        artist="Artista",
        duration=180.0,
        user=name,
        remote_path="uno",
        size=1000,
        ext=".flac",
    )


def test_poll_is_a_quarter_second():
    assert POLL_SECONDS == 0.25


def test_stall_timer_restarts_when_bytes_grow():
    now = [0.0]
    timer = StallTimer(10, lambda: now[0])

    now[0] = 9.0
    assert timer.stalled(0) is False
    now[0] = 12.0
    assert timer.stalled(5) is False
    now[0] = 21.0
    assert timer.stalled(5) is False
    now[0] = 22.0
    assert timer.stalled(5) is True


def test_stall_timer_exposes_seconds_without_data():
    now = [0.0]
    timer = StallTimer(10, lambda: now[0])

    now[0] = 3.0
    assert timer.waited() == pytest.approx(3.0)

    timer.stalled(10)
    assert timer.waited() == 0.0


def test_stall_message_names_the_user_and_the_wait():
    assert stall_message(candidate("flacwarrior"), 180) == (
        "flacwarrior no envió datos en 180 s"
    )
