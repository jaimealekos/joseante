"""Pruebas del módulo encoders: detección y caché del codificador H.264."""

import subprocess
from types import SimpleNamespace

import pytest

from joseante import encoders


@pytest.fixture(autouse=True)
def reset_cache():
    """Cada prueba parte de una caché limpia y no la deja sucia."""
    encoders._resolved = False
    encoders._cached_encoder = None
    yield
    encoders._resolved = False
    encoders._cached_encoder = None


def test_candidates_are_in_preference_order_with_their_args():
    names = [candidate.name for candidate in encoders.CANDIDATES]

    assert names == ["h264_nvenc", "h264_qsv", "h264_amf"]
    assert encoders.CANDIDATES[0].args == ("-preset", "p4", "-cq", "23")
    assert encoders.CANDIDATES[1].args == (
        "-preset",
        "medium",
        "-global_quality",
        "23",
    )
    assert encoders.CANDIDATES[2].args == (
        "-quality",
        "quality",
        "-rc",
        "cqp",
        "-qp_i",
        "22",
        "-qp_p",
        "24",
    )


def test_detect_skips_failing_nvenc_and_returns_qsv():
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if "h264_nvenc" in command:
            return SimpleNamespace(returncode=1)
        return SimpleNamespace(returncode=0)

    result = encoders.detect(run=run)

    assert result == encoders.CANDIDATES[1]
    assert len(calls) == 2
    assert calls[0][calls[0].index("-c:v") + 1] == "h264_nvenc"
    assert calls[1][calls[1].index("-c:v") + 1] == "h264_qsv"


def test_detect_command_uses_ffmpeg_hidden_and_short_timeout():
    seen = {}

    def run(command, **kwargs):
        seen["command"] = command
        seen["kwargs"] = kwargs
        return SimpleNamespace(returncode=0)

    encoders.detect(ffmpeg="C:/tools/ffmpeg.exe", run=run)

    command = seen["command"]
    assert command[0] == "C:/tools/ffmpeg.exe"
    assert command[command.index("-i") + 1] == "color=c=black:s=256x256:d=0.2"
    assert command[-3:] == ["-f", "null", "-"]
    assert seen["kwargs"]["timeout"] == encoders.DETECT_TIMEOUT
    assert seen["kwargs"]["creationflags"] == getattr(
        subprocess, "CREATE_NO_WINDOW", 0
    )


def test_detect_returns_none_when_every_candidate_fails():
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=1)

    assert encoders.detect(run=run) is None
    assert len(calls) == len(encoders.CANDIDATES)


def test_detect_raises_when_ffmpeg_cannot_run_at_all():
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        raise FileNotFoundError("no está ffmpeg")

    with pytest.raises(encoders.FfmpegMissing):
        encoders.detect(run=run)
    assert len(calls) == len(encoders.CANDIDATES)


def test_cached_does_not_remember_a_missing_ffmpeg(monkeypatch):
    results = [encoders.FfmpegMissing("x"), encoders.CANDIDATES[0]]

    def fake_detect(*, ffmpeg="ffmpeg", run=None):
        result = results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(encoders, "detect", fake_detect)
    monkeypatch.setattr(encoders, "_resolved", False)
    assert encoders.cached() is None
    assert encoders.cached() == encoders.CANDIDATES[0]


def test_detect_continues_after_timeout():
    def run(command, **kwargs):
        if "h264_nvenc" in command:
            raise subprocess.TimeoutExpired(command, 20)
        return SimpleNamespace(returncode=0)

    assert encoders.detect(run=run) == encoders.CANDIDATES[1]


def test_cached_calls_detect_only_once(monkeypatch):
    calls = []
    candidate = encoders.CANDIDATES[0]

    def fake_detect(*, ffmpeg="ffmpeg", run=None):
        calls.append(ffmpeg)
        return candidate

    monkeypatch.setattr(encoders, "detect", fake_detect)

    assert encoders.cached("ffmpeg") == candidate
    assert encoders.cached("ffmpeg") == candidate
    assert calls == ["ffmpeg"]
