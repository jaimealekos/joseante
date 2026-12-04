"""Pruebas del módulo converter."""

import json
import shutil
import subprocess
import threading
from pathlib import Path

import pytest

from joseante import converter, proc
from joseante.album import TrackTags
from joseante.encoders import CANDIDATES
from joseante.converter import (
    COVER_CROP,
    PREVIEW_SIZE,
    ConversionError,
    MediaInfo,
    VideoInfo,
    build_command,
    build_mp3_command,
    build_tag_command,
    choose_mp3_bitrate,
    convert,
    convert_to_mp3,
    make_cover_preview,
    parse_progress_line,
    probe_audio_bitrate,
    probe_media,
    probe_video,
    tag_audio,
    tag_mp3,
)
from joseante.proc import ProcessResult

NVENC = CANDIDATES[0]
QSV = CANDIDATES[1]


def _probe_json(video_codec="h264", audio_codec="aac", duration="60.0"):
    """JSON de ffprobe con un stream de vídeo y, si procede, uno de audio."""
    streams = [{"codec_type": "video", "codec_name": video_codec}]
    if audio_codec:
        streams.append({"codec_type": "audio", "codec_name": audio_codec})
    return json.dumps({"streams": streams, "format": {"duration": duration}})


def _install_runner(
    monkeypatch,
    *,
    probe_stdout,
    progress_lines=(),
    returncode=0,
    stderr="",
    create_output=True,
    calls=None,
):
    """Instala un ``run_streaming`` falso que simula ffprobe y ffmpeg."""

    def runner(command, *, on_line=None, **kwargs):
        if calls is not None:
            calls.append(command)
        if command[0] == "ffprobe":
            return ProcessResult(0, probe_stdout, "")
        if on_line is not None:
            for line in progress_lines:
                on_line(line)
        if create_output and returncode == 0:
            Path(command[-1]).write_text("convertido")
        return ProcessResult(returncode, "", stderr)

    monkeypatch.setattr(converter.proc, "run_streaming", runner)


def test_probe_video_reads_first_streams_and_duration(monkeypatch):
    monkeypatch.setattr(
        converter.proc,
        "run_streaming",
        lambda command, **kwargs: ProcessResult(0, _probe_json(), ""),
    )

    info = probe_video(Path("entrada.mkv"))

    assert info == VideoInfo("h264", "aac", 60.0)


def test_probe_video_without_audio_reports_empty_codec(monkeypatch):
    monkeypatch.setattr(
        converter.proc,
        "run_streaming",
        lambda command, **kwargs: ProcessResult(
            0, _probe_json(audio_codec=""), ""
        ),
    )

    info = probe_video(Path("entrada.mkv"))

    assert info.audio_codec == ""
    assert info.duration == 60.0


def test_probe_video_failure_includes_stderr(monkeypatch):
    monkeypatch.setattr(
        converter.proc,
        "run_streaming",
        lambda command, **kwargs: ProcessResult(1, "", "ffprobe: no such file"),
    )

    with pytest.raises(ConversionError) as excinfo:
        probe_video(Path("entrada.mkv"))

    assert "no such file" in str(excinfo.value)


def test_probe_video_illegible_json_raises(monkeypatch):
    monkeypatch.setattr(
        converter.proc,
        "run_streaming",
        lambda command, **kwargs: ProcessResult(0, "no es json", ""),
    )

    with pytest.raises(ConversionError):
        probe_video(Path("entrada.mkv"))


def test_probe_video_missing_binary_raises(monkeypatch):
    def runner(command, **kwargs):
        raise FileNotFoundError("no está")

    monkeypatch.setattr(converter.proc, "run_streaming", runner)

    with pytest.raises(ConversionError) as excinfo:
        probe_video(Path("entrada.mkv"))

    assert "ffprobe" in str(excinfo.value)


def test_probe_media_reads_size_codecs_and_duration(monkeypatch):
    payload = json.dumps(
        {
            "streams": [
                {"codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080},
                {"codec_type": "audio", "codec_name": "aac"},
            ],
            "format": {"duration": "42.5"},
        }
    )
    monkeypatch.setattr(
        converter.proc,
        "run_streaming",
        lambda command, **kwargs: ProcessResult(0, payload, ""),
    )

    assert probe_media(Path("entrada.mp4")) == MediaInfo(
        1920, 1080, 42.5, "h264", "aac"
    )


def test_probe_media_without_video_reports_zeros(monkeypatch):
    payload = json.dumps(
        {
            "streams": [{"codec_type": "audio", "codec_name": "mp3"}],
            "format": {},
        }
    )
    monkeypatch.setattr(
        converter.proc,
        "run_streaming",
        lambda command, **kwargs: ProcessResult(0, payload, ""),
    )

    assert probe_media(Path("entrada.mp3")) == MediaInfo(
        0, 0, 0.0, "", "mp3"
    )


def test_probe_media_failure_raises(monkeypatch):
    monkeypatch.setattr(
        converter.proc,
        "run_streaming",
        lambda command, **kwargs: ProcessResult(1, "", "ffprobe: roto"),
    )

    with pytest.raises(ConversionError) as excinfo:
        probe_media(Path("entrada.mp4"))

    assert "roto" in str(excinfo.value)



def test_build_command_h264_aac_copies_both(tmp_path):
    command = build_command(
        Path("in.mkv"),
        tmp_path / "out.mp4",
        video_codec="h264",
        audio_codec="aac",
        encoder=QSV,
    )

    assert "-c:v" in command
    assert command[command.index("-c:v") + 1] == "copy"
    assert "-c:a" in command
    assert command[command.index("-c:a") + 1] == "copy"
    assert "h264_nvenc" not in command


def test_build_command_recodes_video_with_qsv_and_audio(tmp_path):
    command = build_command(
        Path("in.mkv"),
        tmp_path / "out.mp4",
        video_codec="vp9",
        audio_codec="opus",
        encoder=QSV,
    )

    for token in (
        "-c:v",
        "h264_qsv",
        "-preset",
        "medium",
        "-global_quality",
        "23",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-progress",
        "pipe:1",
    ):
        assert token in command


def test_build_command_without_encoder_rejects_non_h264(tmp_path):
    with pytest.raises(ConversionError) as excinfo:
        build_command(
            Path("in.mkv"),
            tmp_path / "out.mp4",
            video_codec="vp9",
            audio_codec="opus",
            encoder=None,
        )

    assert str(excinfo.value) == (
        "Este equipo no tiene codificador H.264 por hardware "
        "(NVIDIA, Intel o AMD) y el vídeo no viene en H.264."
    )


def test_build_command_h264_remuxes_video_but_reencodes_audio(tmp_path):
    command = build_command(
        Path("in.mkv"),
        tmp_path / "out.mp4",
        video_codec="h264",
        audio_codec="opus",
        encoder=QSV,
    )

    assert command[command.index("-c:v") + 1] == "copy"
    assert command[command.index("-c:a") + 1] == "aac"
    assert "h264_nvenc" not in command


def test_build_command_h264_copy_works_with_no_encoder(tmp_path):
    command = build_command(
        Path("in.mkv"),
        tmp_path / "out.mp4",
        video_codec="h264",
        audio_codec="aac",
        encoder=None,
    )

    assert command[command.index("-c:v") + 1] == "copy"


def test_build_command_layout_matches_contract(tmp_path):
    command = build_command(
        Path("in.mkv"),
        tmp_path / "out.mp4",
        video_codec="h264",
        audio_codec="opus",
        encoder=None,
    )

    assert command == [
        "ffmpeg",
        "-y",
        "-i",
        "in.mkv",
        "-map",
        "0",
        "-c:v",
        "copy",
        "-c:a",
        "aac",
        "-b:a",
        "192k",
        "-c:s",
        "mov_text",
        "-movflags",
        "+faststart",
        "-progress",
        "pipe:1",
        "-nostats",
        str(tmp_path / "out.mp4"),
    ]


def test_parse_progress_line_valid():
    assert parse_progress_line("out_time_ms=30000000", 60.0) == 0.5


def test_parse_progress_line_invalid():
    assert parse_progress_line("foo", 60.0) is None


def test_parse_progress_line_clamps_over_duration():
    assert parse_progress_line("out_time_ms=90000000", 60.0) == 1.0


def test_parse_progress_line_unknown_duration():
    assert parse_progress_line("out_time_ms=30000000", float("inf")) is None


def test_convert_skips_ffmpeg_for_mp4_h264_aac(monkeypatch, tmp_path):
    source = tmp_path / "video.mp4"
    source.write_text("ya convertido")
    monkeypatch.setattr(
        converter,
        "probe_video",
        lambda path, *, ffprobe="ffprobe": VideoInfo("h264", "aac", 60.0),
    )

    def runner(*args, **kwargs):
        raise AssertionError("run_streaming no debe llamarse")

    monkeypatch.setattr(converter.proc, "run_streaming", runner)

    result = convert(
        source, output_dir=tmp_path, on_progress=lambda p: None, encoder=None
    )

    assert result == source


def test_convert_skips_ffmpeg_for_mp4_h264_without_audio(monkeypatch, tmp_path):
    source = tmp_path / "video.mp4"
    source.write_text("ya convertido")
    monkeypatch.setattr(
        converter,
        "probe_video",
        lambda path, *, ffprobe="ffprobe": VideoInfo("h264", "", 60.0),
    )

    def runner(*args, **kwargs):
        raise AssertionError("run_streaming no debe llamarse")

    monkeypatch.setattr(converter.proc, "run_streaming", runner)

    result = convert(
        source, output_dir=tmp_path, on_progress=lambda p: None, encoder=None
    )

    assert result == source


def test_convert_vp9_reports_increasing_progress_and_returns_mp4(
    monkeypatch, tmp_path
):
    source = tmp_path / "video.mkv"
    source.write_text("entrada")
    _install_runner(
        monkeypatch,
        probe_stdout=_probe_json(video_codec="vp9", audio_codec="opus"),
        progress_lines=[
            "out_time_ms=6000000",
            "out_time_ms=30000000",
        ],
    )
    received = []

    result = convert(
        source, output_dir=tmp_path, on_progress=received.append, encoder=QSV
    )

    assert result == tmp_path / "video.mp4"
    assert result.is_file()
    fractions = [progress.fraction for progress in received]
    assert all(a < b for a, b in zip(fractions, fractions[1:]))
    assert fractions[-1] == 1.0


def test_convert_h264_mkv_uses_remux(monkeypatch, tmp_path):
    source = tmp_path / "video.mkv"
    source.write_text("entrada")
    calls = []
    _install_runner(
        monkeypatch,
        probe_stdout=_probe_json(video_codec="h264", audio_codec="aac"),
        calls=calls,
    )

    result = convert(
        source, output_dir=tmp_path, on_progress=lambda p: None, encoder=None
    )

    assert result == tmp_path / "video.mp4"
    assert result.is_file()
    ffmpeg_command = calls[-1]
    assert ffmpeg_command[ffmpeg_command.index("-c:v") + 1] == "copy"


def test_convert_ffmpeg_failure_raises(monkeypatch, tmp_path):
    source = tmp_path / "video.mkv"
    source.write_text("entrada")
    _install_runner(
        monkeypatch,
        probe_stdout=_probe_json(video_codec="vp9", audio_codec="opus"),
        returncode=1,
        stderr="h264_nvenc no disponible",
        create_output=False,
    )

    with pytest.raises(ConversionError) as excinfo:
        convert(
            source, output_dir=tmp_path, on_progress=lambda p: None, encoder=QSV
        )

    assert "h264_nvenc no disponible" in str(excinfo.value)
    assert "Comprueba que el codificador Intel Quick Sync funcione" in str(
        excinfo.value
    )


def test_convert_missing_output_raises(monkeypatch, tmp_path):
    source = tmp_path / "video.mkv"
    source.write_text("entrada")
    _install_runner(
        monkeypatch,
        probe_stdout=_probe_json(video_codec="vp9", audio_codec="opus"),
        create_output=False,
    )

    with pytest.raises(ConversionError) as excinfo:
        convert(
            source, output_dir=tmp_path, on_progress=lambda p: None, encoder=QSV
        )

    assert "no generó el fichero final" in str(excinfo.value)


def test_convert_missing_binary_raises(monkeypatch, tmp_path):
    source = tmp_path / "video.mkv"
    source.write_text("entrada")
    monkeypatch.setattr(
        converter,
        "probe_video",
        lambda path, *, ffprobe="ffprobe": VideoInfo("vp9", "opus", 60.0),
    )

    def runner(command, **kwargs):
        raise FileNotFoundError("no está")

    monkeypatch.setattr(converter.proc, "run_streaming", runner)

    with pytest.raises(ConversionError) as excinfo:
        convert(
            source, output_dir=tmp_path, on_progress=lambda p: None, encoder=QSV
        )

    assert "falta ffmpeg" in str(excinfo.value)


def test_convert_identical_output_writes_tmp_and_replaces(monkeypatch, tmp_path):
    source = tmp_path / "video.mp4"
    source.write_text("original")
    calls = []
    _install_runner(
        monkeypatch,
        probe_stdout=_probe_json(video_codec="vp9", audio_codec="aac"),
        calls=calls,
    )

    result = convert(
        source, output_dir=tmp_path, on_progress=lambda p: None, encoder=QSV
    )

    assert result == source
    assert source.read_text() == "convertido"
    assert not (tmp_path / "video.tmp.mp4").exists()
    assert calls[-1][-1] == str(tmp_path / "video.tmp.mp4")


def test_convert_failure_removes_tmp_file(monkeypatch, tmp_path):
    source = tmp_path / "video.mp4"
    source.write_text("original")
    monkeypatch.setattr(
        converter,
        "probe_video",
        lambda path, *, ffprobe="ffprobe": VideoInfo("vp9", "aac", 60.0),
    )

    def runner(command, *, on_line=None, **kwargs):
        Path(command[-1]).write_text("parcial")
        return ProcessResult(1, "", "falló")

    monkeypatch.setattr(converter.proc, "run_streaming", runner)

    with pytest.raises(ConversionError):
        convert(
            source, output_dir=tmp_path, on_progress=lambda p: None, encoder=QSV
        )

    assert not (tmp_path / "video.tmp.mp4").exists()
    assert source.read_text() == "original"


def test_convert_forwards_cancel_to_ffmpeg(monkeypatch, tmp_path):
    source = tmp_path / "video.mkv"
    source.write_text("entrada")
    cancel = threading.Event()
    seen = []

    def runner(command, *, on_line=None, cancel=None, **kwargs):
        if command[0] == "ffprobe":
            return ProcessResult(
                0, _probe_json(video_codec="vp9", audio_codec="opus"), ""
            )
        seen.append(cancel)
        Path(command[-1]).write_text("convertido")
        return ProcessResult(0, "", "")

    monkeypatch.setattr(converter.proc, "run_streaming", runner)

    result = convert(
        source,
        output_dir=tmp_path,
        on_progress=lambda progress: None,
        encoder=QSV,
        cancel=cancel,
    )

    assert result == tmp_path / "video.mp4"
    assert seen == [cancel]


def _install_mp3_runner(
    monkeypatch,
    *,
    progress_lines=(),
    returncode=0,
    stderr="",
    create_output=True,
    calls=None,
):
    """Instala un ``run_streaming`` falso que simula solo la llamada a ffmpeg."""

    def runner(command, *, on_line=None, **kwargs):
        if calls is not None:
            calls.append(command)
        if on_line is not None:
            for line in progress_lines:
                on_line(line)
        if create_output:
            Path(command[-1]).write_text("mp3")
        return ProcessResult(returncode, "", stderr)

    monkeypatch.setattr(converter.proc, "run_streaming", runner)


def _probe_payload(streams, fmt):
    return json.dumps({"streams": streams, "format": fmt})


def test_probe_audio_bitrate_falls_back_to_format(monkeypatch):
    payload = _probe_payload(
        [{"codec_type": "audio", "codec_name": "opus"}], {"bit_rate": "106064"}
    )
    monkeypatch.setattr(
        converter.proc,
        "run_streaming",
        lambda command, **kwargs: ProcessResult(0, payload, ""),
    )

    assert probe_audio_bitrate(Path("audio.webm")) == 106


def test_probe_audio_bitrate_prefers_audio_stream(monkeypatch):
    payload = _probe_payload(
        [
            {
                "codec_type": "audio",
                "codec_name": "mp3",
                "bit_rate": "160000",
            }
        ],
        {"bit_rate": "200000"},
    )
    monkeypatch.setattr(
        converter.proc,
        "run_streaming",
        lambda command, **kwargs: ProcessResult(0, payload, ""),
    )

    assert probe_audio_bitrate(Path("audio.mp3")) == 160


def test_probe_audio_bitrate_without_data_returns_none(monkeypatch):
    payload = _probe_payload(
        [{"codec_type": "audio", "codec_name": "opus"}], {}
    )
    monkeypatch.setattr(
        converter.proc,
        "run_streaming",
        lambda command, **kwargs: ProcessResult(0, payload, ""),
    )

    assert probe_audio_bitrate(Path("audio.webm")) is None


def test_choose_mp3_bitrate_max_rounds_up_to_standard():
    assert choose_mp3_bitrate("max", 135.3) == 160
    assert choose_mp3_bitrate("max", 128) == 128
    assert choose_mp3_bitrate("max", None) == 320
    assert choose_mp3_bitrate("max", 400) == 320


def test_choose_mp3_bitrate_explicit_standard():
    assert choose_mp3_bitrate("192", None) == 192


@pytest.mark.parametrize("requested", ["193", "x"])
def test_choose_mp3_bitrate_invalid_raises(requested):
    with pytest.raises(ValueError):
        choose_mp3_bitrate(requested, None)


def test_build_mp3_command_without_cover_or_tags(tmp_path):
    command = build_mp3_command(
        Path("in.webm"), tmp_path / "out.mp3", bitrate_kbps=192
    )

    assert "-vn" in command
    assert command[command.index("-c:a") + 1] == "libmp3lame"
    assert command[command.index("-b:a") + 1] == "192k"
    assert command[command.index("-id3v2_version") + 1] == "3"
    assert "-metadata" not in command


def test_build_mp3_command_with_cover_and_tags(tmp_path):
    tags = TrackTags(
        artist="Artista",
        title="Canción",
        album="LP",
        year="2021",
        track=3,
        total=12,
    )
    cover = tmp_path / "cover.jpg"

    command = build_mp3_command(
        Path("in.webm"),
        tmp_path / "out.mp3",
        bitrate_kbps=320,
        tags=tags,
        cover=cover,
    )

    assert str(cover) in command
    assert command[command.index("-map") + 1] == "0:a:0"
    assert "1:v:0" in command
    assert "attached_pic" in command
    assert COVER_CROP in command
    assert "artist=Artista" in command
    assert "album_artist=Artista" in command
    assert "title=Canción" in command
    assert "album=LP" in command
    assert "date=2021" in command
    assert "track=3/12" in command
    assert "-vn" not in command


def test_build_mp3_command_track_without_total(tmp_path):
    tags = TrackTags(
        artist="Artista",
        title="Canción",
        album="",
        year="",
        track=5,
        total=0,
    )

    command = build_mp3_command(
        Path("in.webm"), tmp_path / "out.mp3", bitrate_kbps=192, tags=tags
    )

    assert "track=5" in command
    assert "album=" not in command
    assert "date=" not in command


def test_convert_to_mp3_max_probes_bitrate_when_unknown(monkeypatch, tmp_path):
    source = tmp_path / "tema.webm"
    source.write_text("entrada")
    output = tmp_path / "tema.mp3"
    monkeypatch.setattr(
        converter,
        "probe_video",
        lambda path, *, ffprobe="ffprobe": VideoInfo("", "opus", 60.0),
    )
    probed = []
    monkeypatch.setattr(
        converter,
        "probe_audio_bitrate",
        lambda path, *, ffprobe="ffprobe": (probed.append(path), 130)[1],
    )
    calls = []
    _install_mp3_runner(
        monkeypatch,
        progress_lines=["out_time_ms=6000000", "out_time_ms=30000000"],
        calls=calls,
    )
    received = []

    result = convert_to_mp3(
        source,
        output_path=output,
        bitrate="max",
        on_progress=received.append,
    )

    assert probed == [source]
    assert calls[-1][calls[-1].index("-b:a") + 1] == "160k"
    assert result == output
    assert output.is_file()
    fractions = [progress.fraction for progress in received]
    assert all(a < b for a, b in zip(fractions, fractions[1:]))
    assert fractions[-1] == 1.0


def test_convert_to_mp3_known_source_skips_bitrate_probe(monkeypatch, tmp_path):
    source = tmp_path / "tema.webm"
    source.write_text("entrada")
    output = tmp_path / "tema.mp3"
    monkeypatch.setattr(
        converter,
        "probe_video",
        lambda path, *, ffprobe="ffprobe": VideoInfo("", "opus", 60.0),
    )

    def boom(*args, **kwargs):
        raise AssertionError("no debe pedir el bitrate de origen")

    monkeypatch.setattr(converter, "probe_audio_bitrate", boom)
    calls = []
    _install_mp3_runner(monkeypatch, calls=calls)

    result = convert_to_mp3(
        source,
        output_path=output,
        bitrate="max",
        on_progress=lambda progress: None,
        source_kbps=130,
    )

    assert calls[-1][calls[-1].index("-b:a") + 1] == "160k"
    assert result == output


def test_convert_to_mp3_forwards_cover_and_tags(monkeypatch, tmp_path):
    source = tmp_path / "tema.webm"
    source.write_text("entrada")
    output = tmp_path / "tema.mp3"
    cover = tmp_path / "cover.jpg"
    tags = TrackTags(
        artist="Artista",
        title="Canción",
        album="LP",
        year="2021",
        track=3,
        total=12,
    )
    monkeypatch.setattr(
        converter,
        "probe_video",
        lambda path, *, ffprobe="ffprobe": VideoInfo("", "opus", 60.0),
    )
    calls = []
    _install_mp3_runner(monkeypatch, calls=calls)

    result = convert_to_mp3(
        source,
        output_path=output,
        bitrate="192",
        on_progress=lambda progress: None,
        tags=tags,
        cover=cover,
    )

    command = calls[-1]
    assert str(cover) in command
    assert "attached_pic" in command
    assert "artist=Artista" in command
    assert "album_artist=Artista" in command
    assert "title=Canción" in command
    assert result == output


def test_convert_to_mp3_ffmpeg_failure_raises_and_removes_output(
    monkeypatch, tmp_path
):
    source = tmp_path / "tema.webm"
    source.write_text("entrada")
    output = tmp_path / "tema.mp3"
    monkeypatch.setattr(
        converter,
        "probe_video",
        lambda path, *, ffprobe="ffprobe": VideoInfo("", "opus", 60.0),
    )
    _install_mp3_runner(
        monkeypatch, returncode=1, stderr="lame falló", create_output=True
    )

    with pytest.raises(ConversionError) as excinfo:
        convert_to_mp3(
            source,
            output_path=output,
            bitrate="192",
            on_progress=lambda progress: None,
        )

    assert "lame falló" in str(excinfo.value)
    assert not output.exists()


def test_convert_to_mp3_invalid_bitrate_wrapped(monkeypatch, tmp_path):
    source = tmp_path / "tema.webm"
    source.write_text("entrada")
    output = tmp_path / "tema.mp3"
    monkeypatch.setattr(
        converter,
        "probe_video",
        lambda path, *, ffprobe="ffprobe": VideoInfo("", "opus", 60.0),
    )
    _install_mp3_runner(monkeypatch)

    with pytest.raises(ConversionError) as excinfo:
        convert_to_mp3(
            source,
            output_path=output,
            bitrate="193",
            on_progress=lambda progress: None,
        )

    assert "bitrate MP3 no válido" in str(excinfo.value)


def test_build_mp3_command_without_bitrate_copies_audio(tmp_path):
    command = build_mp3_command(
        Path("in.mp3"), tmp_path / "out.mp3", bitrate_kbps=None
    )

    assert command[command.index("-c:a") + 1] == "copy"
    assert "libmp3lame" not in command


def test_build_mp3_command_with_tags_adds_album_artist(tmp_path):
    tags = TrackTags(
        artist="Artista",
        title="Canción",
        album="",
        year="",
        track=0,
        total=0,
    )

    command = build_mp3_command(
        Path("in.mp3"), tmp_path / "out.mp3", bitrate_kbps=None, tags=tags
    )

    assert "artist=Artista" in command
    assert "album_artist=Artista" in command
    assert command.index("album_artist=Artista") == command.index("artist=Artista") + 2


def _tags_reference():
    return TrackTags(
        artist="Artista",
        title="Canción",
        album="LP",
        year="2021",
        track=3,
        total=12,
    )


def test_tag_mp3_copies_with_tags_and_reports_progress(monkeypatch, tmp_path):
    source = tmp_path / "tema.mp3"
    source.write_text("mp3 original")
    output = tmp_path / "salida.mp3"
    calls = []
    _install_mp3_runner(
        monkeypatch, progress_lines=["out_time_ms=30000000"], calls=calls
    )
    monkeypatch.setattr(
        converter,
        "probe_video",
        lambda path, *, ffprobe="ffprobe": VideoInfo("", "mp3", 60.0),
    )
    received = []

    result = tag_mp3(
        source,
        output_path=output,
        tags=_tags_reference(),
        on_progress=received.append,
    )

    command = calls[-1]
    assert command[command.index("-c:a") + 1] == "copy"
    assert "libmp3lame" not in command
    assert "artist=Artista" in command
    assert "album_artist=Artista" in command
    assert result == output
    assert output.is_file()
    assert source.exists()
    assert received[-1].fraction == 1.0


def test_tag_mp3_failure_raises_removes_output_and_keeps_input(
    monkeypatch, tmp_path
):
    source = tmp_path / "tema.mp3"
    source.write_text("mp3 original")
    output = tmp_path / "salida.mp3"
    _install_mp3_runner(monkeypatch, returncode=1, stderr="falló el etiquetado")
    monkeypatch.setattr(
        converter,
        "probe_video",
        lambda path, *, ffprobe="ffprobe": VideoInfo("", "mp3", 60.0),
    )

    with pytest.raises(ConversionError) as excinfo:
        tag_mp3(source, output_path=output, tags=_tags_reference())

    assert "falló el etiquetado" in str(excinfo.value)
    assert not output.exists()
    assert source.exists()


def test_tag_mp3_survives_probe_failure(monkeypatch, tmp_path):
    source = tmp_path / "tema.mp3"
    source.write_text("mp3 original")
    output = tmp_path / "salida.mp3"
    _install_mp3_runner(monkeypatch)

    def boom(path, *, ffprobe="ffprobe"):
        raise ConversionError("ffprobe no disponible")

    monkeypatch.setattr(converter, "probe_video", boom)
    received = []

    result = tag_mp3(
        source,
        output_path=output,
        tags=_tags_reference(),
        on_progress=received.append,
    )

    assert result == output
    assert [progress.fraction for progress in received] == [1.0]


def test_make_cover_preview_builds_scaled_png(monkeypatch, tmp_path):
    cover = tmp_path / "cover.jpg"
    dest = tmp_path / "preview.png"
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        Path(command[-1]).write_text("png")
        return ProcessResult(0, "", "")

    monkeypatch.setattr(converter.proc, "run_streaming", runner)

    result = make_cover_preview(cover, dest)

    assert result == dest
    command = calls[-1]
    assert f"{COVER_CROP},scale={PREVIEW_SIZE}:{PREVIEW_SIZE}" in command
    assert command[command.index("-frames:v") + 1] == "1"


def test_make_cover_preview_failure_raises(monkeypatch, tmp_path):
    cover = tmp_path / "cover.jpg"
    dest = tmp_path / "preview.png"
    monkeypatch.setattr(
        converter.proc,
        "run_streaming",
        lambda command, **kwargs: ProcessResult(1, "", "filtro inválido"),
    )

    with pytest.raises(ConversionError) as excinfo:
        make_cover_preview(cover, dest)

    assert "No se pudo preparar la vista previa" in str(excinfo.value)
    assert not dest.exists()


def test_tag_mp3_missing_binary_raises_without_output(monkeypatch, tmp_path):
    source = tmp_path / "tema.mp3"
    source.write_text("mp3 original")
    output = tmp_path / "salida.mp3"
    monkeypatch.setattr(
        converter,
        "probe_video",
        lambda path, *, ffprobe="ffprobe": VideoInfo("", "mp3", 60.0),
    )

    def runner(command, **kwargs):
        raise FileNotFoundError("no está")

    monkeypatch.setattr(converter.proc, "run_streaming", runner)

    with pytest.raises(ConversionError) as excinfo:
        tag_mp3(source, output_path=output, tags=_tags_reference())

    assert "falta ffmpeg" in str(excinfo.value)
    assert not output.exists()
    assert source.exists()


def test_make_cover_preview_missing_binary_raises(monkeypatch, tmp_path):
    def runner(command, **kwargs):
        raise FileNotFoundError("no está")

    monkeypatch.setattr(converter.proc, "run_streaming", runner)

    with pytest.raises(ConversionError) as excinfo:
        make_cover_preview(tmp_path / "cover.jpg", tmp_path / "preview.png")

    assert "No se pudo preparar la vista previa" in str(excinfo.value)


def test_tag_mp3_output_equal_to_input_raises(monkeypatch, tmp_path):
    source = tmp_path / "tema.mp3"
    source.write_text("mp3 original")

    def boom(command, **kwargs):
        raise AssertionError("no debe ejecutar ffmpeg")

    monkeypatch.setattr(converter.proc, "run_streaming", boom)

    with pytest.raises(ConversionError):
        tag_mp3(source, output_path=source, tags=_tags_reference())

    assert source.exists()


def test_make_cover_preview_empty_stderr_uses_fallback(monkeypatch, tmp_path):
    monkeypatch.setattr(
        converter.proc,
        "run_streaming",
        lambda command, **kwargs: ProcessResult(1, "", ""),
    )

    with pytest.raises(ConversionError) as excinfo:
        make_cover_preview(tmp_path / "cover.jpg", tmp_path / "preview.png")

    assert "ffmpeg no generó el PNG" in str(excinfo.value)


# --- Ampliación: etiquetar sin recodificar MP3 y FLAC ---------------------


def _various_tags():
    return TrackTags(
        artist="Autor",
        title="Canción",
        album="Lista",
        year="2026",
        track=3,
        total=12,
        album_artist="Various Artists",
    )


def _tag_command(output_name, *, tags=None, cover=None):
    return build_tag_command(
        Path("in.audio"),
        Path(output_name),
        tags=tags if tags is not None else _tags_reference(),
        cover=cover,
        ffmpeg="ffmpeg",
    )


def _fake_probe(path, *, ffprobe="ffprobe"):
    return VideoInfo("", "flac", 60.0)


def test_build_tag_command_mp3():
    command = _tag_command("out.mp3")

    assert command[command.index("-c:a") + 1] == "copy"
    assert command[command.index("-map_metadata") + 1] == "-1"
    assert command[command.index("-id3v2_version") + 1] == "3"
    assert command[command.index("-progress") + 1] == "pipe:1"
    assert "-vn" in command
    assert "track=3/12" in command
    assert not any(part.startswith("TRACKTOTAL") for part in command)
    assert "libmp3lame" not in command
    assert command[-1] == "out.mp3"


def test_build_tag_command_flac():
    command = _tag_command("out.flac")

    assert command[command.index("-c:a") + 1] == "copy"
    assert command[command.index("-map_metadata") + 1] == "-1"
    assert "-id3v2_version" not in command
    assert "track=3" in command
    assert "TRACKTOTAL=12" in command
    assert "track=3/12" not in command
    assert command[-1] == "out.flac"


def test_build_tag_command_extension_ignores_case():
    assert "-id3v2_version" not in _tag_command("OUT.FLAC")
    assert "-id3v2_version" in _tag_command("OUT.MP3")


@pytest.mark.parametrize("name", ["out.txt", "out", "out.flac.part"])
def test_build_tag_command_other_extension_raises(name):
    with pytest.raises(ConversionError) as excinfo:
        _tag_command(name)
    assert "extensión" in str(excinfo.value)


def test_build_tag_command_m4a_copies_audio_and_metadata():
    command = _tag_command("out.m4a")

    assert command[command.index("-c:a") + 1] == "copy"
    assert command[command.index("-map_metadata") + 1] == "-1"
    assert "-id3v2_version" not in command
    assert "artist=Artista" in command
    assert "title=Canción" in command
    assert command[-1] == "out.m4a"


def test_build_tag_command_webm_skips_unsupported_cover(tmp_path):
    cover = tmp_path / "cover.jpg"
    command = _tag_command("out.webm", cover=cover)

    assert "-vn" in command
    assert str(cover) not in command
    assert command[command.index("-c:a") + 1] == "copy"


@pytest.mark.parametrize("name", ["out.mp3", "out.flac", "out.m4a"])
def test_build_tag_command_with_cover(tmp_path, name):
    cover = tmp_path / "cover.jpg"

    command = _tag_command(name, cover=cover)

    assert str(cover) in command
    assert "1:v:0" in command
    assert COVER_CROP in command
    assert "attached_pic" in command
    assert "-vn" not in command


@pytest.mark.parametrize("name", ["out.mp3", "out.flac"])
def test_build_tag_command_album_artist_differs_from_artist(name):
    command = _tag_command(name, tags=_various_tags())

    assert "artist=Autor" in command
    assert "album_artist=Various Artists" in command


def test_build_tag_command_album_artist_defaults_to_artist():
    assert "album_artist=Artista" in _tag_command("out.flac")


def test_build_tag_command_flac_single_has_no_numbering():
    command = _tag_command("out.flac", tags=TrackTags("A", "T", "", "", 0, 0))

    assert not any(part.startswith(("track=", "TRACKTOTAL=")) for part in command)


def test_build_mp3_command_writes_album_artist_of_playlist(tmp_path):
    command = build_mp3_command(
        Path("in.mp3"), tmp_path / "out.mp3", bitrate_kbps=None, tags=_various_tags()
    )

    assert "album_artist=Various Artists" in command
    assert "artist=Autor" in command


def test_tag_audio_returns_output_and_reports_progress(monkeypatch, tmp_path):
    source = tmp_path / "tema.flac"
    source.write_text("flac original")
    output = tmp_path / "salida.flac"
    calls = []
    _install_mp3_runner(
        monkeypatch, progress_lines=["out_time_ms=30000000"], calls=calls
    )
    monkeypatch.setattr(converter, "probe_video", _fake_probe)
    received = []

    result = tag_audio(
        source, output_path=output, tags=_tags_reference(), on_progress=received.append
    )

    assert result == output
    assert source.exists()
    assert [item.fraction for item in received] == [0.5, 1.0]
    assert calls[-1][-1] == str(output)


def test_tag_audio_failure_removes_output_and_keeps_input(monkeypatch, tmp_path):
    source = tmp_path / "tema.flac"
    source.write_text("flac original")
    output = tmp_path / "salida.flac"
    _install_mp3_runner(monkeypatch, returncode=1, stderr="falló el etiquetado")
    monkeypatch.setattr(converter, "probe_video", _fake_probe)

    with pytest.raises(ConversionError) as excinfo:
        tag_audio(source, output_path=output, tags=_tags_reference())

    assert "falló el etiquetado" in str(excinfo.value)
    assert not output.exists()
    assert source.exists()


def test_tag_audio_survives_probe_failure(monkeypatch, tmp_path):
    source = tmp_path / "tema.flac"
    source.write_text("flac original")
    _install_mp3_runner(monkeypatch)

    def failing_probe(path, *, ffprobe="ffprobe"):
        raise ConversionError("sin ffprobe")

    monkeypatch.setattr(converter, "probe_video", failing_probe)
    received = []

    tag_audio(
        source,
        output_path=tmp_path / "salida.flac",
        tags=_tags_reference(),
        on_progress=received.append,
    )

    assert received[-1].fraction == 1.0


def test_tag_audio_forwards_cancel(monkeypatch, tmp_path):
    source = tmp_path / "tema.flac"
    source.write_text("flac original")
    received = []

    def runner(command, *, on_line=None, cancel=None, **kwargs):
        received.append(cancel)
        return ProcessResult(1, "", "cancelado")

    monkeypatch.setattr(converter.proc, "run_streaming", runner)
    monkeypatch.setattr(converter, "probe_video", _fake_probe)
    cancel = threading.Event()

    with pytest.raises(ConversionError):
        tag_audio(
            source,
            output_path=tmp_path / "salida.flac",
            tags=_tags_reference(),
            cancel=cancel,
        )

    assert received == [cancel]


def test_tag_audio_output_equal_to_input_raises(tmp_path):
    source = tmp_path / "tema.flac"
    source.write_text("flac original")

    with pytest.raises(ConversionError):
        tag_audio(source, output_path=source, tags=_tags_reference())

    assert source.exists()


def test_tag_audio_bad_extension_raises_without_running(monkeypatch, tmp_path):
    source = tmp_path / "tema.flac"
    source.write_text("flac original")

    def unexpected_run(*args, **kwargs):
        raise AssertionError("no debe lanzar ffmpeg")

    monkeypatch.setattr(converter.proc, "run_streaming", unexpected_run)

    with pytest.raises(ConversionError):
        tag_audio(source, output_path=tmp_path / "salida.txt", tags=_tags_reference())


def _require_ffmpeg():
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        pytest.skip("hace falta ffmpeg y ffprobe")


def _run_tool(*args):
    result = subprocess.run(
        args, capture_output=True, check=True, creationflags=proc.creation_flags()
    )
    return result.stdout.decode("utf-8")


def _make_flac_and_cover(folder):
    """FLAC con etiquetas previas y JPEG generados con `lavfi`."""
    flac = folder / "origen.flac"
    cover = folder / "portada.jpg"
    _run_tool(
        "ffmpeg", "-y", "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
        "-metadata", "artist=Viejo", "-metadata", "comment=Etiqueta previa",
        "-metadata", "genre=Previo", str(flac),
    )
    _run_tool(
        "ffmpeg", "-y", "-f", "lavfi", "-i", "color=c=red:s=64x48",
        "-frames:v", "1", str(cover),
    )
    return flac, cover


def _audio_md5(path):
    return _run_tool(
        "ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0", "-f", "md5", "-"
    ).strip()


def _tag_real_flac(tmp_path):
    flac, cover = _make_flac_and_cover(tmp_path)
    output = tmp_path / "salida.flac"
    tag_audio(flac, output_path=output, tags=_various_tags(), cover=cover)
    return flac, output


def test_tag_audio_real_flac_has_tags_and_cover(tmp_path):
    _require_ffmpeg()
    _, output = _tag_real_flac(tmp_path)

    payload = json.loads(
        _run_tool(
            "ffprobe", "-v", "error", "-print_format", "json",
            "-show_format", "-show_streams", str(output),
        )
    )
    tags = {key.lower(): value for key, value in payload["format"]["tags"].items()}

    assert tags["artist"] == "Autor"
    assert tags["album_artist"] == "Various Artists"
    assert tags["title"] == "Canción"
    assert tags["album"] == "Lista"
    assert tags["date"] == "2026"
    assert tags["track"] == "3"
    assert tags["tracktotal"] == "12"
    assert "comment" not in tags
    assert "genre" not in tags
    videos = [s for s in payload["streams"] if s["codec_type"] == "video"]
    assert len(videos) == 1
    assert videos[0]["disposition"]["attached_pic"] == 1
    assert videos[0]["width"] == videos[0]["height"]


def test_tag_audio_real_flac_keeps_audio(tmp_path):
    _require_ffmpeg()
    source, output = _tag_real_flac(tmp_path)

    assert _audio_md5(output) == _audio_md5(source)
