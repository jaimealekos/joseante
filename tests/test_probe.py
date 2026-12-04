"""Pruebas del sondeo de enlaces con yt-dlp, sin red ni subprocesos reales."""

import json

import pytest

from joseante import probe as probe_module
from joseante.cookies import CookieSource
from joseante.probe import LinkInfo, ProbeError, probe
from joseante.proc import ProcessResult, ProcessTimeoutError

NO_COOKIES = CookieSource("none", "")


def fake_run(payload, *, returncode=0, stderr=""):
    """Runner de prueba: devuelve el JSON dado y guarda la orden."""
    commands = []

    def run(command, *, cancel=None, timeout=None):
        commands.append(list(command))
        return ProcessResult(returncode, json.dumps(payload), stderr)

    run.commands = commands
    return run


def test_probe_x_post_with_two_entries():
    payload = {
        "_type": "playlist",
        "extractor_key": "Twitter",
        "title": "Un post",
        "entries": [{"id": "1"}, {"id": "2"}],
    }
    run = fake_run(payload)

    info = probe("https://x.com/u/status/1", cookie_source=NO_COOKIES, run=run)

    assert info == LinkInfo(
        site="X",
        title="Un post",
        count=2,
        is_list=True,
        list_kind="post",
        has_list_param=False,
    )


def test_probe_youtube_video_inside_a_list_has_list_param():
    payload = {"extractor_key": "Youtube", "title": "Un vídeo", "id": "x"}
    run = fake_run(payload)

    info = probe(
        "https://www.youtube.com/watch?v=x&list=PL123",
        cookie_source=NO_COOKIES,
        run=run,
    )

    assert info.site == "YouTube"
    assert info.title == "Un vídeo"
    assert info.count == 1
    assert info.is_list is False
    assert info.list_kind == "playlist"
    assert info.has_list_param is True


def test_probe_youtube_playlist_counts_entries():
    payload = {
        "_type": "playlist",
        "extractor_key": "youtube:tab",
        "title": "Mi lista",
        "entries": [{"id": "1"}, {"id": "2"}, {"id": "3"}],
    }
    run = fake_run(payload)

    info = probe(
        "https://www.youtube.com/playlist?list=PL123",
        cookie_source=NO_COOKIES,
        run=run,
    )

    assert info.site == "YouTube"
    assert info.count == 3
    assert info.is_list is True
    assert info.list_kind == "playlist"
    assert info.has_list_param is False


def test_probe_unknown_extractor_is_capitalized():
    payload = {"extractor_key": "foo:tab", "title": ""}
    run = fake_run(payload)

    info = probe("https://foo.test/v", cookie_source=NO_COOKIES, run=run)

    assert info.site == "Foo"
    assert info.title == ""
    assert info.count == 1


def test_probe_sends_the_contract_flags_and_cookies():
    run = fake_run({"extractor_key": "Youtube", "title": "x"})

    probe(
        "https://www.youtube.com/watch?v=x",
        cookie_source=CookieSource("file", "cookies.txt"),
        yt_dlp="mi-yt-dlp",
        run=run,
    )

    command = run.commands[0]
    assert command[0] == "mi-yt-dlp"
    for token in ("-J", "--flat-playlist", "--no-playlist", "--no-warnings"):
        assert token in command
    assert command[command.index("--encoding") + 1] == "utf-8"
    assert command[command.index("--remote-components") + 1] == "ejs:github"
    assert command[command.index("--cookies") + 1] == "cookies.txt"
    assert command[-1] == "https://www.youtube.com/watch?v=x"


def test_probe_uses_the_last_stderr_line_on_error():
    run = fake_run(None, returncode=1, stderr="línea uno\nERROR: vídeo privado\n")

    with pytest.raises(ProbeError) as excinfo:
        probe("https://x.test/v", cookie_source=NO_COOKIES, run=run)

    assert "ERROR: vídeo privado" in str(excinfo.value)
    assert "línea uno" not in str(excinfo.value)


def test_probe_without_stderr_mentions_the_exit_code():
    run = fake_run(None, returncode=2)

    with pytest.raises(ProbeError) as excinfo:
        probe("https://x.test/v", cookie_source=NO_COOKIES, run=run)

    assert "código de salida 2" in str(excinfo.value)


def test_probe_missing_ytdlp_is_a_probe_error():
    def run(command, *, cancel=None, timeout=None):
        raise FileNotFoundError("no está")

    with pytest.raises(ProbeError) as excinfo:
        probe("https://x.test/v", cookie_source=NO_COOKIES, run=run)

    assert "yt-dlp no encontrado" in str(excinfo.value)


def test_probe_unreadable_json_is_a_probe_error():
    def run(command, *, cancel=None, timeout=None):
        return ProcessResult(0, "{roto", "")

    with pytest.raises(ProbeError) as excinfo:
        probe("https://x.test/v", cookie_source=NO_COOKIES, run=run)

    assert "JSON ilegible" in str(excinfo.value)


def test_site_name_matches_extractor_variants_by_prefix():
    assert probe_module._site_name("youtubetab") == "YouTube"
    assert probe_module._site_name("vimeoalbum") == "Vimeo"
    assert probe_module._site_name("rumble") == "Rumble"


def test_probe_timeout_reports_the_seconds():
    def run(command, *, cancel=None, timeout=None):
        raise ProcessTimeoutError("tardó")

    with pytest.raises(ProbeError) as excinfo:
        probe("https://x.test/v", cookie_source=NO_COOKIES, run=run)

    assert str(excinfo.value) == "yt-dlp no respondió en 30 s"
