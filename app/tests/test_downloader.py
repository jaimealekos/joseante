"""Pruebas del módulo downloader."""

import json
import threading
from pathlib import Path

import pytest

from joseante import downloader
from joseante.cookies import CookieSource
from joseante.downloader import (
    INFO_FIELDS,
    DownloadError,
    build_command,
    download,
    parse_info_lines,
    parse_progress_line,
    parse_speed,
)
from joseante.proc import ProcessResult

NO_COOKIES = CookieSource("none", "")
PRINT_TEMPLATE = (
    "after_move:%(.{filepath,title,track,artist,artists,creator,uploader,"
    "channel,album,playlist_title,upload_date,playlist_index,abr})j"
)


def _build(tmp_path, *, cookie_source=NO_COOKIES, path_file=None, **overrides):
    """Orden de yt-dlp con los valores por defecto de la prueba."""
    return build_command(
        overrides.pop("url", "https://ejemplo/v"),
        output_dir=tmp_path,
        cookie_source=cookie_source,
        path_file=path_file if path_file is not None else tmp_path / "rutas.txt",
        **overrides,
    )


def _fake_download(*, paths=(), progress=(), returncode=0, stderr=""):
    """Runner simulado: escribe en el ``path_file`` y emite el progreso dado."""

    def runner(command, *, on_line=None, cancel=None, **kwargs):
        index = command.index("--print-to-file")
        path_file = Path(command[index + 2])
        body = "\n".join(json.dumps({"filepath": str(path)}) for path in paths)
        path_file.write_text(body + ("\n" if body else ""), encoding="utf-8")
        if on_line is not None:
            for line in progress:
                on_line(line)
        return ProcessResult(returncode, "", stderr)

    return runner


# --- build_command -----------------------------------------------------------


def test_build_command_default_scope_is_single_video(tmp_path):
    command = _build(tmp_path)

    assert "--no-playlist" in command
    index = command.index("--playlist-items")
    assert command[index + 1] == "1"
    assert "--yes-playlist" not in command
    assert "--ignore-errors" not in command


def test_build_command_playlist_scope_and_template(tmp_path):
    command = _build(tmp_path, playlist=True)

    assert "--yes-playlist" in command
    assert "--ignore-errors" in command
    assert "--no-playlist" not in command
    index = command.index("-o")
    assert command[index + 1].startswith("%(playlist_index)02d - ")


def test_build_command_video_format(tmp_path):
    command = _build(tmp_path)

    index = command.index("-f")
    assert command[index + 1] == "bv*+ba/b"
    merge = command.index("--merge-output-format")
    assert command[merge + 1] == "mkv"


def test_build_command_audio_only_format(tmp_path):
    command = _build(tmp_path, audio_only=True)

    index = command.index("-f")
    assert command[index + 1] == "ba/b"
    assert "--merge-output-format" not in command


def test_build_command_prefer_h264_sets_format_sort(tmp_path):
    command = _build(tmp_path, prefer_h264=True)

    index = command.index("-S")
    assert command[index + 1] == "vcodec:h264,res,acodec:aac"


def test_build_command_without_prefer_h264_has_no_sort(tmp_path):
    assert "-S" not in _build(tmp_path)


def test_build_command_prefer_h264_ignored_for_audio_only(tmp_path):
    command = _build(tmp_path, prefer_h264=True, audio_only=True)

    assert "-S" not in command


def test_build_command_video_quality_combines_with_h264_sort(tmp_path):
    command = _build(tmp_path, prefer_h264=True, video_quality="1080")

    index = command.index("-S")
    assert command[index + 1] == "vcodec:h264,res:1080,acodec:aac"


def test_build_command_video_quality_without_h264_only_sets_res(tmp_path):
    command = _build(tmp_path, video_quality="720")

    index = command.index("-S")
    assert command[index + 1] == "res:720"


def test_build_command_video_quality_max_without_h264_has_no_sort(tmp_path):
    assert "-S" not in _build(tmp_path, video_quality="max")


def test_build_command_subtitles_embed_and_choose_languages(tmp_path):
    command = _build(
        tmp_path,
        subtitles=True,
        subtitle_langs="es,en",
    )

    assert "--write-subs" in command
    assert "--write-auto-subs" in command
    assert "--embed-subs" in command
    index = command.index("--sub-langs")
    assert command[index + 1] == "es,en"


def test_build_command_empty_subtitle_languages_use_the_default(tmp_path):
    command = _build(tmp_path, subtitles=True, subtitle_langs="")

    index = command.index("--sub-langs")
    assert command[index + 1] == "es,en"


def test_build_command_section_with_from_and_to(tmp_path):
    command = _build(tmp_path, section_from="1:20", section_to="3:45")

    index = command.index("--download-sections")
    assert command[index + 1] == "*1:20-3:45"


def test_build_command_section_only_until_starts_at_zero(tmp_path):
    command = _build(tmp_path, section_to="2:00")

    index = command.index("--download-sections")
    assert command[index + 1] == "*0-2:00"


def test_build_command_section_only_from_ends_at_infinity(tmp_path):
    command = _build(tmp_path, section_from="0:30")

    index = command.index("--download-sections")
    assert command[index + 1] == "*0:30-inf"


def test_build_command_thumbnail_requested(tmp_path):
    command = _build(tmp_path, with_thumbnail=True)

    assert "--write-thumbnail" in command
    index = command.index("--convert-thumbnails")
    assert command[index + 1] == "jpg"


def test_build_command_thumbnail_absent_by_default(tmp_path):
    assert "--write-thumbnail" not in _build(tmp_path)


def test_build_command_thumbnail_disables_playlist_thumbnail(tmp_path):
    command = _build(tmp_path, with_thumbnail=True)

    index = command.index("pl_thumbnail:")
    assert command[index - 1] == "-o"


def test_build_command_no_playlist_thumbnail_option_by_default(tmp_path):
    assert "pl_thumbnail:" not in _build(tmp_path)


def test_build_command_print_to_file_and_cookies(tmp_path):
    path_file = tmp_path / "rutas.txt"
    command = _build(
        tmp_path,
        path_file=path_file,
        cookie_source=CookieSource("file", "cookies.txt"),
    )

    # El único --print es el del título; el progreso sigue saliendo por
    # --progress aunque --print implique --quiet.
    assert command[command.index("--print") + 1] == "before_dl:" + downloader.TITLE_PREFIX + "%(title)s"
    assert command[command.index("--encoding") + 1] == "utf-8"
    index = command.index("--print-to-file")
    assert command[index + 1] == PRINT_TEMPLATE
    assert command[index + 2] == str(path_file)
    assert "--cookies" in command
    assert "cookies.txt" in command
    assert command[-1] == "https://ejemplo/v"


def test_build_command_without_cookies_has_no_cookie_args(tmp_path):
    assert "--cookies" not in _build(tmp_path)


def test_build_command_progress_template_carries_playlist_fields(tmp_path):
    command = _build(tmp_path)

    index = command.index("--progress-template")
    template = command[index + 1]
    assert template.startswith("download:")
    assert "%(info.playlist_index)s" in template
    assert "%(info.n_entries)s" in template


def test_info_fields_match_contract():
    assert INFO_FIELDS == (
        "filepath",
        "title",
        "track",
        "artist",
        "artists",
        "creator",
        "uploader",
        "channel",
        "album",
        "playlist_title",
        "upload_date",
        "playlist_index",
        "abr",
    )


# --- parse_speed -------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("1.50MiB/s", 1572864.0),
        ("800KiB/s", 800 * 1024.0),
        ("2.00MiB/s", 2 * 1024.0 * 1024.0),
        ("1.2MB/s", 1_200_000.0),
    ],
)
def test_parse_speed_units(text, expected):
    assert parse_speed(text) == pytest.approx(expected, abs=1.0)


@pytest.mark.parametrize("text", ["N/A", "", "Unknown"])
def test_parse_speed_empty_is_zero(text):
    assert parse_speed(text) == 0.0


# --- parse_progress_line -----------------------------------------------------


def test_parse_progress_line_five_fields():
    parsed = parse_progress_line("50.0%|1.00MiB/s|00:10|3|12")

    assert parsed is not None
    fraction, speed, eta, index, total = parsed
    assert fraction == pytest.approx(0.5)
    assert speed == pytest.approx(1048576.0, abs=1.0)
    assert eta == 10.0
    assert (index, total) == (3, 12)


def test_parse_progress_line_three_fields_has_no_indices():
    parsed = parse_progress_line("download: 12.5%|1.50MiB/s|00:30")

    assert parsed is not None
    fraction, speed, eta, index, total = parsed
    assert fraction == pytest.approx(0.125)
    assert speed == pytest.approx(1572864.0, abs=1.0)
    assert eta == 30.0
    assert (index, total) == (0, 0)


def test_parse_progress_line_without_download_prefix():
    """yt-dlp quita el prefijo ``download:`` de la plantilla en su salida."""
    parsed = parse_progress_line(" 12.8%|  75.95KiB/s|Unknown")

    assert parsed is not None
    fraction, speed, eta, index, total = parsed
    assert fraction == pytest.approx(0.128)
    assert speed == pytest.approx(75.95 * 1024.0, abs=1.0)
    assert eta == float("inf")
    assert (index, total) == (0, 0)


def test_parse_progress_line_na_indices_are_zero():
    parsed = parse_progress_line("50%|1MiB/s|00:10|NA|NA")

    assert parsed is not None
    assert parsed[3:] == (0, 0)


def test_parse_progress_line_non_integer_indices_are_zero():
    parsed = parse_progress_line("50%|1MiB/s|00:10|dos|cuatro")

    assert parsed is not None
    assert parsed[3:] == (0, 0)


def test_parse_progress_line_zero_indices_are_zero():
    parsed = parse_progress_line("50%|1MiB/s|00:10|0|0")

    assert parsed is not None
    assert parsed[3:] == (0, 0)


def test_parse_progress_line_wrong_field_count():
    assert parse_progress_line("50.0%|1.00MiB/s|00:10|3") is None


def test_parse_progress_line_unknown_speed_is_zero():
    parsed = parse_progress_line(" 10.0%|Unknown|00:10")

    assert parsed is not None
    assert parsed[1] == 0.0
    assert parsed[2] == 10.0


def test_parse_progress_line_not_progress():
    assert parse_progress_line("una línea cualquiera") is None


def test_parse_progress_line_non_numeric_percent():
    assert parse_progress_line("download: abc|1.50MiB/s|00:30") is None


def test_parse_progress_line_unknown_speed_unit():
    assert parse_progress_line("download: 50.0%|5.0XiB/s|00:30") is None


def test_parse_progress_line_clamps_and_parses_hours():
    parsed = parse_progress_line("download: 150.0%|N/A|01:02:03|1|1")

    assert parsed is not None
    fraction, speed, eta, index, total = parsed
    assert fraction == 1.0
    assert speed == 0.0
    assert eta == 3723.0
    assert (index, total) == (1, 1)


# --- parse_info_lines --------------------------------------------------------


def test_parse_info_lines_keeps_valid_in_order(tmp_path):
    first = tmp_path / "canción ｜ uno.mkv"
    second = tmp_path / "vídeo dos.mkv"
    first.write_text("a")
    second.write_text("b")
    text = "\n".join(
        [
            json.dumps({"filepath": str(first), "title": "uno"}),
            "{rota",
            json.dumps({"filepath": str(tmp_path / "no-existe.mkv")}),
            json.dumps({"filepath": str(second), "title": "dos"}),
        ]
    )

    items = parse_info_lines(text)

    assert [item.path for item in items] == [first, second]
    assert items[0].info["title"] == "uno"


def test_parse_info_lines_ignores_non_dict_and_bad_filepath(tmp_path):
    target = tmp_path / "video.mkv"
    target.write_text("a")
    text = "\n".join(
        [
            "[1, 2]",
            json.dumps({"filepath": 5}),
            json.dumps({"nofilepath": "x"}),
            json.dumps({"filepath": str(tmp_path)}),
            json.dumps({"filepath": str(target)}),
        ]
    )

    items = parse_info_lines(text)

    assert [item.path for item in items] == [target]


def test_parse_info_lines_finds_sibling_thumbnail(tmp_path):
    target = tmp_path / "video.mkv"
    target.write_text("a")
    thumbnail = target.with_suffix(".jpg")
    thumbnail.write_text("img")

    items = parse_info_lines(json.dumps({"filepath": str(target)}))

    assert items[0].thumbnail == thumbnail


def test_parse_info_lines_without_thumbnail(tmp_path):
    target = tmp_path / "video.mkv"
    target.write_text("a")

    items = parse_info_lines(json.dumps({"filepath": str(target)}))

    assert items[0].thumbnail is None


def test_parse_info_lines_discards_repeated_paths(tmp_path):
    target = tmp_path / "video.mkv"
    target.write_text("a")
    line = json.dumps({"filepath": str(target), "title": "x"})

    items = parse_info_lines(line + "\n" + line)

    assert len(items) == 1


def test_parse_info_lines_empty_text(tmp_path):
    assert parse_info_lines("") == []


# --- download ----------------------------------------------------------------


def test_download_returns_items_and_increasing_progress(monkeypatch, tmp_path):
    target = tmp_path / "video.mkv"
    target.write_text("contenido")
    monkeypatch.setattr(
        downloader.proc,
        "run_streaming",
        _fake_download(
            paths=[target],
            progress=[
                "download:  10.0%|1.00MiB/s|00:50",
                "download:  55.0%|2.00MiB/s|00:20",
            ],
        ),
    )
    received = []

    items = download(
        "https://ejemplo/v",
        output_dir=tmp_path,
        cookie_source=NO_COOKIES,
        on_progress=received.append,
    )

    assert [item.path for item in items] == [target]
    fractions = [progress.fraction for progress in received]
    assert all(a < b for a, b in zip(fractions, fractions[1:]))
    assert fractions[-1] == 1.0


def test_download_reports_each_title_and_keeps_it_out_of_progress(monkeypatch, tmp_path):
    target = tmp_path / "video.mkv"
    target.write_text("contenido")
    monkeypatch.setattr(
        downloader.proc,
        "run_streaming",
        _fake_download(
            paths=[target],
            progress=[
                downloader.TITLE_PREFIX + "Brutilovah - qué pedazo 😂",
                "download:  50.0%|1.00MiB/s|00:10",
            ],
        ),
    )
    titles, received = [], []

    download(
        "https://ejemplo/v",
        output_dir=tmp_path,
        cookie_source=NO_COOKIES,
        on_progress=received.append,
        on_title=titles.append,
    )

    assert titles == ["Brutilovah - qué pedazo 😂"]
    assert all(progress.message == "" for progress in received)


def test_download_playlist_scales_progress_and_messages(monkeypatch, tmp_path):
    target = tmp_path / "video.mkv"
    target.write_text("contenido")
    monkeypatch.setattr(
        downloader.proc,
        "run_streaming",
        _fake_download(
            paths=[target],
            progress=["download: 50.0%|1.00MiB/s|00:10|2|4"],
        ),
    )
    received = []

    items = download(
        "https://ejemplo/v",
        output_dir=tmp_path,
        cookie_source=NO_COOKIES,
        on_progress=received.append,
        playlist=True,
    )

    assert [item.path for item in items] == [target]
    assert received[0].fraction == pytest.approx(0.375)
    assert received[0].message == "Elemento 2/4"
    assert received[-1].fraction == 1.0


def test_download_playlist_total_one_does_not_scale(monkeypatch, tmp_path):
    target = tmp_path / "video.mkv"
    target.write_text("contenido")
    monkeypatch.setattr(
        downloader.proc,
        "run_streaming",
        _fake_download(
            paths=[target],
            progress=["download: 50.0%|1.00MiB/s|00:10|1|1"],
        ),
    )
    received = []

    download(
        "https://ejemplo/v",
        output_dir=tmp_path,
        cookie_source=NO_COOKIES,
        on_progress=received.append,
        playlist=True,
    )

    assert received[0].fraction == pytest.approx(0.5)
    assert received[0].message == ""


def test_download_simple_failure_raises_even_with_items(monkeypatch, tmp_path):
    target = tmp_path / "video.mkv"
    target.write_text("contenido")
    monkeypatch.setattr(
        downloader.proc,
        "run_streaming",
        _fake_download(paths=[target], returncode=1, stderr="boom de red"),
    )

    with pytest.raises(DownloadError) as excinfo:
        download(
            "https://ejemplo/v",
            output_dir=tmp_path,
            cookie_source=NO_COOKIES,
            on_progress=lambda progress: None,
        )

    assert "boom de red" in str(excinfo.value)


def test_download_playlist_partial_failure_returns_items(monkeypatch, tmp_path):
    target = tmp_path / "video.mkv"
    target.write_text("contenido")
    monkeypatch.setattr(
        downloader.proc,
        "run_streaming",
        _fake_download(paths=[target], returncode=1, stderr="parcial"),
    )

    items = download(
        "https://ejemplo/v",
        output_dir=tmp_path,
        cookie_source=NO_COOKIES,
        on_progress=lambda progress: None,
        playlist=True,
    )

    assert [item.path for item in items] == [target]


def test_download_playlist_failure_without_items_raises(monkeypatch, tmp_path):
    monkeypatch.setattr(
        downloader.proc,
        "run_streaming",
        _fake_download(returncode=1, stderr="todo mal"),
    )

    with pytest.raises(DownloadError) as excinfo:
        download(
            "https://ejemplo/v",
            output_dir=tmp_path,
            cookie_source=NO_COOKIES,
            on_progress=lambda progress: None,
            playlist=True,
        )

    assert "todo mal" in str(excinfo.value)


def test_download_success_without_items_raises(monkeypatch, tmp_path):
    monkeypatch.setattr(
        downloader.proc, "run_streaming", _fake_download(returncode=0)
    )

    with pytest.raises(DownloadError) as excinfo:
        download(
            "https://ejemplo/v",
            output_dir=tmp_path,
            cookie_source=NO_COOKIES,
            on_progress=lambda progress: None,
        )

    assert "no informó de ningún fichero final" in str(excinfo.value)


def test_download_retries_once_when_retry_returns_true(monkeypatch, tmp_path):
    target = tmp_path / "video.mkv"
    target.write_text("contenido")
    calls = []

    def runner(command, *, on_line=None, cancel=None, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            return ProcessResult(1, "", "fallo temporal")
        index = command.index("--print-to-file")
        Path(command[index + 2]).write_text(
            json.dumps({"filepath": str(target)}), encoding="utf-8"
        )
        return ProcessResult(0, "", "")

    monkeypatch.setattr(downloader.proc, "run_streaming", runner)

    items = download(
        "https://ejemplo/v",
        output_dir=tmp_path,
        cookie_source=NO_COOKIES,
        on_progress=lambda progress: None,
        on_error_retry=lambda: True,
    )

    assert [item.path for item in items] == [target]
    assert len(calls) == 2


def test_download_retry_clears_path_file_from_first_attempt(monkeypatch, tmp_path):
    first_item = tmp_path / "primero.mkv"
    second_item = tmp_path / "segundo.mkv"
    first_item.write_text("a")
    second_item.write_text("b")
    calls = []

    def runner(command, *, on_line=None, cancel=None, **kwargs):
        calls.append(1)
        index = command.index("--print-to-file")
        path_file = Path(command[index + 2])
        if len(calls) == 1:
            path_file.write_text(
                json.dumps({"filepath": str(first_item)}), encoding="utf-8"
            )
            return ProcessResult(1, "", "fallo temporal")
        path_file.write_text(
            json.dumps({"filepath": str(second_item)}), encoding="utf-8"
        )
        return ProcessResult(0, "", "")

    monkeypatch.setattr(downloader.proc, "run_streaming", runner)

    items = download(
        "https://ejemplo/v",
        output_dir=tmp_path,
        cookie_source=NO_COOKIES,
        on_progress=lambda progress: None,
        on_error_retry=lambda: True,
    )

    assert [item.path for item in items] == [second_item]


def test_download_does_not_retry_when_retry_returns_false(monkeypatch, tmp_path):
    calls = []

    def runner(command, *, on_line=None, cancel=None, **kwargs):
        calls.append(1)
        return ProcessResult(1, "", "fallo")

    monkeypatch.setattr(downloader.proc, "run_streaming", runner)

    with pytest.raises(DownloadError):
        download(
            "https://ejemplo/v",
            output_dir=tmp_path,
            cookie_source=NO_COOKIES,
            on_progress=lambda progress: None,
            on_error_retry=lambda: False,
        )

    assert len(calls) == 1


def test_download_missing_binary_raises(monkeypatch, tmp_path):
    def runner(command, *, on_line=None, cancel=None, **kwargs):
        raise FileNotFoundError("no está")

    monkeypatch.setattr(downloader.proc, "run_streaming", runner)

    with pytest.raises(DownloadError) as excinfo:
        download(
            "https://ejemplo/v",
            output_dir=tmp_path,
            cookie_source=NO_COOKIES,
            on_progress=lambda progress: None,
        )

    assert "yt-dlp no encontrado" in str(excinfo.value)


def test_download_forwards_cancel_to_run_streaming(monkeypatch, tmp_path):
    target = tmp_path / "video.mkv"
    target.write_text("contenido")
    cancel = threading.Event()
    seen = []

    def runner(command, *, on_line=None, cancel=None, **kwargs):
        seen.append(cancel)
        index = command.index("--print-to-file")
        Path(command[index + 2]).write_text(
            json.dumps({"filepath": str(target)}), encoding="utf-8"
        )
        return ProcessResult(0, "", "")

    monkeypatch.setattr(downloader.proc, "run_streaming", runner)

    items = download(
        "https://ejemplo/v",
        output_dir=tmp_path,
        cookie_source=NO_COOKIES,
        on_progress=lambda progress: None,
        cancel=cancel,
    )

    assert [item.path for item in items] == [target]
    assert seen == [cancel]


def test_download_cancelled_is_not_retried(monkeypatch, tmp_path):
    cancel = threading.Event()
    cancel.set()
    attempts = []
    retries = []

    def runner(command, *, on_line=None, cancel=None, **kwargs):
        attempts.append(1)
        return ProcessResult(1, "", "cancelado")

    monkeypatch.setattr(downloader.proc, "run_streaming", runner)

    with pytest.raises(DownloadError):
        download(
            "https://ejemplo/v",
            output_dir=tmp_path,
            cookie_source=NO_COOKIES,
            on_progress=lambda progress: None,
            on_error_retry=lambda: retries.append(1) or True,
            cancel=cancel,
        )

    assert attempts == [1]
    assert retries == []
