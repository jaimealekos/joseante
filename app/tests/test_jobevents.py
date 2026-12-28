"""Pruebas de jobevents: los tipos que la vista recibe de un trabajo de música."""

from dataclasses import FrozenInstanceError

import pytest

from joseante import jobevents
from joseante.jobevents import SourceUpdate, TrackUpdate


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("PHASE_PENDING", "pendiente"),
        ("PHASE_SEARCHING", "buscando"),
        ("PHASE_FOUND", "encontrada"),
        ("PHASE_CONNECTING", "conectando"),
        ("PHASE_QUEUED", "en-cola"),
        ("PHASE_DOWNLOADING", "bajando"),
        ("PHASE_CONVERTING", "convirtiendo"),
        ("PHASE_TAGGING", "etiquetando"),
        ("PHASE_DONE", "lista"),
        ("PHASE_FAILED", "fallida"),
        ("PHASE_REVIEW", "dudosa"),
        ("PHASE_SKIPPED", "saltada"),
    ],
)
def test_phase_values_are_the_ones_of_the_contract(name, value):
    assert getattr(jobevents, name) == value


def test_source_states_are_the_ones_of_the_contract():
    assert jobevents.SOURCE_TRYING == "probando"
    assert jobevents.SOURCE_DONE == "terminada"
    assert jobevents.SOURCE_DISABLED == "desactivada"


def test_track_update_defaults_mean_unknown():
    update = TrackUpdate(0, 1, "Uno", "Artista", jobevents.PHASE_PENDING)

    assert (update.source, update.user, update.ext, update.error) == ("", "", "", "")
    assert (update.bitrate, update.bytes, update.total) == (0, 0, 0)
    assert (update.fraction, update.speed) == (0.0, 0.0)
    assert (update.waited, update.wait_limit) == (0.0, 0.0)
    assert update.place == -1
    assert (update.attempt, update.attempts) == (1, 1)
    assert update.path == ""


def test_done_track_carries_its_final_file_path():
    update = TrackUpdate(
        0,
        1,
        "Uno",
        "Artista",
        jobevents.PHASE_DONE,
        path="D:/descargas/Artista - Uno.mp3",
    )

    assert update.path == "D:/descargas/Artista - Uno.mp3"


def test_updates_compare_by_value_so_repeats_can_be_detected():
    first = TrackUpdate(0, 1, "Uno", "Artista", jobevents.PHASE_QUEUED, place=3)

    assert first == TrackUpdate(0, 1, "Uno", "Artista", jobevents.PHASE_QUEUED, place=3)
    assert first != TrackUpdate(0, 1, "Uno", "Artista", jobevents.PHASE_QUEUED, place=2)


def test_source_update_reason_is_optional():
    assert SourceUpdate("youtube", jobevents.SOURCE_DONE, 1, 2).reason == ""


def test_updates_are_immutable():
    update = TrackUpdate(0, 1, "Uno", "Artista", jobevents.PHASE_PENDING)
    source = SourceUpdate("youtube", jobevents.SOURCE_TRYING, 1, 0)

    with pytest.raises(FrozenInstanceError):
        update.phase = jobevents.PHASE_DONE
    with pytest.raises(FrozenInstanceError):
        source.found = 1
