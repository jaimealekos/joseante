"""Pruebas del módulo config."""

import configparser
import json
import sys
from pathlib import Path

import pytest

from joseante import config as config_module
from joseante.config import (
    CONFIG_SECTION,
    Config,
    ConfigError,
    MP3_BITRATES,
    OUTPUT_DIR_NAME,
    app_dir,
    data_dir,
    default_config,
    default_config_path,
    load_config,
    save_config,
)


@pytest.fixture
def app_dir_patched(monkeypatch, tmp_path):
    """Hace que `app_dir()` y las Descargas apunten a un temporal por prueba."""
    monkeypatch.setattr(config_module, "app_dir", lambda: tmp_path)
    monkeypatch.setattr(config_module, "_downloads_dir", lambda: tmp_path)
    return tmp_path


def _write(path: Path, text: str) -> None:
    """Escribe un INI de prueba en crudo."""
    path.write_text(text, encoding="utf-8")


def _ini(mapping: dict) -> str:
    """Compone un INI con la sección `[joseante]` a partir de un mapping."""
    lines = [f"[{CONFIG_SECTION}]"]
    for key, value in mapping.items():
        lines.append(f"{key} = {value}")
    return "\n".join(lines) + "\n"


def _read_saved(path: Path) -> dict:
    """Lee el INI guardado y devuelve las claves de la sección como mapping."""
    parser = configparser.ConfigParser(interpolation=None)
    parser.read(path, encoding="utf-8")
    return dict(parser.items(CONFIG_SECTION))


def test_app_dir_without_frozen_is_repo_root(monkeypatch):
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert app_dir() == Path(__file__).resolve().parent.parent


def test_app_dir_with_frozen_uses_executable_dir(monkeypatch, tmp_path):
    executable = tmp_path / "App" / "joseante.exe"
    executable.parent.mkdir()
    executable.write_text("", encoding="utf-8")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(executable))

    assert app_dir() == executable.parent.resolve()


def test_default_output_dir_is_downloads_joseante(app_dir_patched, monkeypatch):
    """Una config nueva guarda en <Descargas>/joseante."""
    monkeypatch.setattr(
        config_module, "_downloads_dir", lambda: app_dir_patched / "Descargas"
    )

    assert default_config().output_dir == app_dir_patched / "Descargas" / "joseante"


def test_data_dir_is_app_dir_when_it_can_be_written(app_dir_patched):
    assert data_dir() == app_dir_patched


def test_data_dir_falls_back_to_localappdata(app_dir_patched, monkeypatch, tmp_path):
    """Sin permiso en la carpeta del exe, se usa LOCALAPPDATA."""
    local = tmp_path / "local"
    monkeypatch.setattr(config_module, "_is_writable", lambda folder: False)
    monkeypatch.setenv("LOCALAPPDATA", str(local))

    assert data_dir() == local / "joseante"


def test_data_dir_keeps_app_dir_if_config_exists_even_read_only(
    app_dir_patched, monkeypatch
):
    """Con config.ini junto al exe se sigue usando esa carpeta (aviso al cargar)."""
    _write(app_dir_patched / "config.ini", _ini({"close_when_done": "true"}))
    monkeypatch.setattr(config_module, "_is_writable", lambda folder: False)

    assert data_dir() == app_dir_patched


def test_load_config_warns_when_the_program_folder_is_read_only(
    app_dir_patched, monkeypatch
):
    _write(app_dir_patched / "config.ini", _ini({"close_when_done": "true"}))
    monkeypatch.setattr(config_module, "_is_writable", lambda folder: False)

    config = load_config()

    assert config.load_notice == config_module.READ_ONLY_NOTICE


def test_paths_use_data_dir_when_the_program_folder_is_read_only(
    app_dir_patched, monkeypatch, tmp_path
):
    local = tmp_path / "local"
    monkeypatch.setattr(config_module, "_is_writable", lambda folder: False)
    monkeypatch.setenv("LOCALAPPDATA", str(local))

    assert default_config_path() == local / "joseante" / "config.ini"
    assert default_config().cookies_file == local / "joseante" / "cookies.txt"


def test_default_config_path(app_dir_patched):
    assert default_config_path() == app_dir_patched / "config.ini"


def test_default_config_values(app_dir_patched):
    config = default_config()

    assert config.output_dir == app_dir_patched / OUTPUT_DIR_NAME
    assert config.tab == "video"
    assert config.video_quality == "max"
    assert config.subtitles is False
    assert config.subtitle_langs == "es,en"
    assert config.audio_format == "mp3"
    assert config.mp3_bitrate == "max"
    assert config.mp3_bitrate in MP3_BITRATES
    assert config.close_when_done is False
    assert config.play_sound_when_done is False
    assert config.notify_when_done is True
    assert config.first_run_done is False
    assert config.cookies_file == app_dir_patched / "cookies.txt"
    assert config.last_update == ""
    assert config.log_lines == 0
    assert config.soulseek_queue_auto == 30


def test_first_run_done_round_trip(app_dir_patched):
    config = default_config()
    config.first_run_done = True
    save_config(config)

    assert load_config().first_run_done is True


def test_load_missing_file_returns_defaults_and_creates_it(app_dir_patched):
    path = app_dir_patched / "config.ini"

    config = load_config()

    assert path.exists()
    assert config == default_config()


def test_load_missing_file_saves_expected_ini(app_dir_patched):
    load_config()

    saved = _read_saved(app_dir_patched / "config.ini")

    assert saved["output_dir"] == str(app_dir_patched / OUTPUT_DIR_NAME)
    assert saved["tab"] == "video"
    assert saved["video_quality"] == "max"
    assert saved["subtitles"] == "false"
    assert saved["subtitle_langs"] == "es,en"
    assert saved["audio_format"] == "mp3"
    assert saved["mp3_bitrate"] == "max"
    assert saved["play_sound_when_done"] == "false"
    assert saved["notify_when_done"] == "true"
    assert saved["first_run_done"] == "false"
    assert saved["cookies_file"] == str(app_dir_patched / "cookies.txt")


def test_saved_ini_has_readable_header_and_section(app_dir_patched):
    save_config(default_config())

    text = (app_dir_patched / "config.ini").read_text(encoding="utf-8")

    assert text.startswith("# Ajustes de joseante")
    assert f"[{CONFIG_SECTION}]" in text
    assert "output_dir = " in text
    assert "soulseek_queue_auto" in text
    assert _read_saved(app_dir_patched / "config.ini")["soulseek_queue_auto"] == "30"


def test_load_partial_applies_defaults_to_missing_keys(app_dir_patched):
    _write(app_dir_patched / "config.ini", _ini({"close_when_done": "true"}))

    config = load_config()

    assert config.close_when_done is True
    assert config.output_dir == app_dir_patched / OUTPUT_DIR_NAME
    assert config.mp3_bitrate == "max"
    assert config.tab == "video"
    assert config.cookies_file == app_dir_patched / "cookies.txt"
    assert config.last_update == ""


def test_new_keys_are_read(app_dir_patched):
    _write(
        app_dir_patched / "config.ini",
        _ini(
            {
                "tab": "audio",
                "video_quality": "1080",
                "subtitles": "true",
                "subtitle_langs": " es, en ",
                "audio_format": "original",
            }
        ),
    )

    config = load_config()

    assert config.tab == "audio"
    assert config.video_quality == "1080"
    assert config.subtitles is True
    assert config.subtitle_langs == "es, en"
    assert config.audio_format == "original"


@pytest.mark.parametrize(
    ("key", "value", "field", "expected"),
    [
        ("tab", "otra", "tab", "video"),
        ("video_quality", "9999", "video_quality", "max"),
        ("subtitles", "quizá", "subtitles", False),
        ("subtitle_langs", "", "subtitle_langs", "es,en"),
        ("audio_format", "wav", "audio_format", "mp3"),
    ],
)
def test_invalid_new_keys_use_the_default(
    app_dir_patched, key, value, field, expected
):
    _write(app_dir_patched / "config.ini", _ini({key: value}))

    assert getattr(load_config(), field) == expected


def test_save_and_load_round_trip(app_dir_patched):
    original = Config(
        output_dir=app_dir_patched / "bajadas",
        tab="audio",
        video_quality="720",
        subtitles=True,
        subtitle_langs="es,en,ja",
        audio_format="original",
        mp3_bitrate="320",
        close_when_done=True,
        play_sound_when_done=True,
        cookies_file=app_dir_patched / "cookies.txt",
        last_update="2026-10-05T00:00:00Z",
    )

    save_config(original)

    assert load_config() == original


def test_relative_output_dir_resolves_against_app_dir(app_dir_patched):
    _write(app_dir_patched / "config.ini", _ini({"output_dir": "descargas"}))

    assert load_config().output_dir == app_dir_patched / "descargas"


def test_absolute_output_dir_is_kept(app_dir_patched):
    other = app_dir_patched.parent / "otra_carpeta"
    _write(app_dir_patched / "config.ini", _ini({"output_dir": str(other)}))

    assert load_config().output_dir == other


def test_relative_cookies_file_resolves_against_app_dir(app_dir_patched):
    _write(app_dir_patched / "config.ini", _ini({"cookies_file": "cookies.txt"}))

    assert load_config().cookies_file == app_dir_patched / "cookies.txt"


def test_empty_output_dir_uses_default(app_dir_patched):
    _write(app_dir_patched / "config.ini", _ini({"output_dir": ""}))

    assert load_config().output_dir == app_dir_patched / OUTPUT_DIR_NAME


def test_empty_cookies_file_uses_default(app_dir_patched):
    _write(app_dir_patched / "config.ini", _ini({"cookies_file": ""}))

    assert load_config().cookies_file == app_dir_patched / "cookies.txt"


def test_bool_accepts_common_tokens(app_dir_patched):
    _write(
        app_dir_patched / "config.ini",
        _ini({"close_when_done": "yes", "play_sound_when_done": "0"}),
    )

    config = load_config()

    assert config.close_when_done is True
    assert config.play_sound_when_done is False


def test_notify_when_done_round_trip(app_dir_patched):
    config = default_config()
    config.notify_when_done = False
    save_config(config)

    assert load_config().notify_when_done is False


def test_mp3_bitrate_is_normalized(app_dir_patched):
    _write(app_dir_patched / "config.ini", _ini({"mp3_bitrate": "  MAX "}))

    assert load_config().mp3_bitrate == "max"


def test_wrong_mp3_bitrate_mentions_key(app_dir_patched):
    _write(app_dir_patched / "config.ini", _ini({"mp3_bitrate": "999"}))

    with pytest.raises(ConfigError) as excinfo:
        load_config()

    assert "mp3_bitrate" in str(excinfo.value)


def test_corrupt_ini_raises_with_path(app_dir_patched):
    path = app_dir_patched / "config.ini"
    _write(path, "{no json")

    with pytest.raises(ConfigError) as excinfo:
        load_config()

    assert str(path) in str(excinfo.value)


def test_ini_without_section_raises_with_path(app_dir_patched):
    path = app_dir_patched / "config.ini"
    _write(path, "output_dir = descargas\n")

    with pytest.raises(ConfigError) as excinfo:
        load_config()

    assert str(path) in str(excinfo.value)


def test_wrong_bool_token_mentions_key(app_dir_patched):
    _write(app_dir_patched / "config.ini", _ini({"close_when_done": "quizá"}))

    with pytest.raises(ConfigError) as excinfo:
        load_config()

    assert "close_when_done" in str(excinfo.value)


def test_brave_debug_port_is_ignored(app_dir_patched):
    _write(app_dir_patched / "config.ini", _ini({"brave_debug_port": "9222x"}))

    config = load_config()

    assert not hasattr(config, "brave_debug_port")
    save_config(config)
    assert "brave_debug_port" not in _read_saved(app_dir_patched / "config.ini")


def test_unknown_keys_are_ignored(app_dir_patched):
    _write(
        app_dir_patched / "config.ini",
        _ini({"output_dir": "descargas", "raro": "x"}),
    )

    config = load_config()

    assert config.output_dir == app_dir_patched / "descargas"


def test_interpolation_is_disabled_for_percent(app_dir_patched):
    _write(app_dir_patched / "config.ini", _ini({"output_dir": "carpeta%20rara"}))

    assert load_config().output_dir == app_dir_patched / "carpeta%20rara"


def test_legacy_ini_move_dir_wins_when_move_when_done(app_dir_patched):
    _write(
        app_dir_patched / "config.ini",
        _ini(
            {
                "download_dir": "D:/a",
                "move_when_done": "true",
                "move_dir": "D:/b",
            }
        ),
    )

    assert load_config().output_dir == Path("D:/b")


def test_legacy_ini_download_dir_used_without_move(app_dir_patched):
    _write(
        app_dir_patched / "config.ini",
        _ini(
            {
                "download_dir": "D:/a",
                "move_when_done": "false",
                "move_dir": "D:/b",
            }
        ),
    )

    assert load_config().output_dir == Path("D:/a")


def test_malformed_legacy_move_when_done_is_ignored(app_dir_patched):
    _write(
        app_dir_patched / "config.ini",
        _ini(
            {
                "download_dir": "D:/a",
                "move_when_done": "quizá",
                "move_dir": "D:/b",
            }
        ),
    )

    assert load_config().output_dir == Path("D:/a")


def test_legacy_empty_move_dir_falls_back_to_download_dir(app_dir_patched):
    _write(
        app_dir_patched / "config.ini",
        _ini(
            {
                "download_dir": "D:/a",
                "move_when_done": "true",
                "move_dir": "",
            }
        ),
    )

    assert load_config().output_dir == Path("D:/a")


def test_legacy_keys_are_not_written(app_dir_patched):
    _write(
        app_dir_patched / "config.ini",
        _ini(
            {
                "download_dir": "D:/a",
                "move_when_done": "true",
                "move_dir": "D:/b",
            }
        ),
    )

    save_config(load_config())

    saved = _read_saved(app_dir_patched / "config.ini")
    assert "download_dir" not in saved
    assert "move_dir" not in saved
    assert "move_when_done" not in saved


def test_legacy_json_is_migrated_on_first_load(app_dir_patched):
    legacy = app_dir_patched / "config.json"
    legacy.write_text(
        json.dumps(
            {
                "download_dir": "mis_videos",
                "move_when_done": True,
                "move_dir": "destino",
                "close_when_done": True,
                "brave_debug_port": 9333,
            }
        ),
        encoding="utf-8",
    )

    config = load_config()

    assert (app_dir_patched / "config.ini").exists()
    assert config.output_dir == app_dir_patched / "destino"
    assert config.close_when_done is True


def test_legacy_json_uses_download_dir_without_move(app_dir_patched):
    (app_dir_patched / "config.json").write_text(
        json.dumps({"download_dir": "mis_videos", "move_when_done": False}),
        encoding="utf-8",
    )

    assert load_config().output_dir == app_dir_patched / "mis_videos"


def test_corrupt_legacy_json_falls_back_to_defaults(app_dir_patched):
    (app_dir_patched / "config.json").write_text("{no json", encoding="utf-8")

    config = load_config()

    assert config == default_config()
    assert (app_dir_patched / "config.ini").exists()


def test_invalid_legacy_json_value_cites_json_path(app_dir_patched):
    legacy = app_dir_patched / "config.json"
    legacy.write_text(json.dumps({"close_when_done": "quizá"}), encoding="utf-8")

    with pytest.raises(ConfigError) as excinfo:
        load_config()

    assert str(legacy) in str(excinfo.value)


def test_explicit_missing_path_ignores_legacy_json(app_dir_patched):
    (app_dir_patched / "config.json").write_text(
        json.dumps({"download_dir": "migrado"}), encoding="utf-8"
    )
    explicit = app_dir_patched / "custom.ini"

    config = load_config(explicit)

    assert explicit.exists()
    assert config.output_dir == app_dir_patched / OUTPUT_DIR_NAME


def test_explicit_path_argument_is_used(app_dir_patched):
    path = app_dir_patched / "custom.ini"
    _write(path, _ini({"close_when_done": "true"}))

    config = load_config(path)

    assert config.close_when_done is True


def test_save_creates_missing_parent_dir(tmp_path):
    nested = tmp_path / "sub" / "config.ini"

    save_config(default_config(), nested)

    assert nested.exists()


def test_save_writes_utf8(app_dir_patched):
    config = default_config()
    config.last_update = "ñ"

    save_config(config)

    text = (app_dir_patched / "config.ini").read_text(encoding="utf-8")
    assert "ñ" in text


def test_default_mp3_bitrate_is_max(app_dir_patched):
    bitrate = default_config().mp3_bitrate

    assert bitrate == "max"
    assert bitrate in MP3_BITRATES


def test_old_ini_takes_spotify_bitrate_as_mp3_bitrate(app_dir_patched):
    _write(
        app_dir_patched / "config.ini",
        _ini(
            {
                "convert_mp3": "true",
                "video_playlist": "true",
                "spotify_bitrate": "192",
            }
        ),
    )

    config = load_config()

    assert config.mp3_bitrate == "192"
    save_config(config)
    saved = _read_saved(app_dir_patched / "config.ini")
    assert "convert_mp3" not in saved
    assert "video_playlist" not in saved
    assert "spotify_bitrate" not in saved
    assert saved["mp3_bitrate"] == "192"


def test_mp3_bitrate_wins_over_old_spotify_bitrate(app_dir_patched):
    _write(
        app_dir_patched / "config.ini",
        _ini({"mp3_bitrate": "128", "spotify_bitrate": "320"}),
    )

    assert load_config().mp3_bitrate == "128"


def test_invalid_old_spotify_bitrate_falls_back_to_max(app_dir_patched):
    _write(app_dir_patched / "config.ini", _ini({"spotify_bitrate": "999"}))

    assert load_config().mp3_bitrate == "max"


# --- Ampliación: fuentes y Soulseek ---------------------------------------


def _load_with(app_dir_patched, *lines):
    path = app_dir_patched / "config.ini"
    path.write_text("[joseante]\n" + "\n".join(lines) + "\n", encoding="utf-8")
    return load_config(path)


def test_sources_and_soulseek_defaults_with_missing_ini(app_dir_patched):
    config = load_config(app_dir_patched / "config.ini")

    assert config.source_order == (
        "soulseek",
        "ytmusic",
        "youtube",
        "soundcloud",
        "bandcamp",
    )
    assert config.source_off == ()
    assert config.soulseek_user == ""
    assert config.soulseek_password == ""
    assert config.soulseek_quality == "flacPreferido"
    assert config.soulseek_port == 2234
    assert config.soulseek_wait == 180
    assert config.log_lines == 0


def test_soulseek_round_trip_keeps_percent_in_password(app_dir_patched):
    path = app_dir_patched / "config.ini"
    config = default_config()
    config.source_order = ("youtube", "soulseek", "ytmusic", "soundcloud", "bandcamp")
    config.source_off = ("soundcloud", "bandcamp")
    config.soulseek_user = "usuario"
    config.soulseek_password = "100%se%(cre)to#;="
    config.soulseek_quality = "flac"
    config.soulseek_port = 50000
    config.soulseek_wait = 30
    config.soulseek_queue_auto = 45
    config.log_lines = 8

    save_config(config, path)
    loaded = load_config(path)

    assert loaded.source_order == config.source_order
    assert loaded.source_off == config.source_off
    assert loaded.soulseek_user == "usuario"
    assert loaded.soulseek_password == "100%se%(cre)to#;="
    assert loaded.soulseek_quality == "flac"
    assert loaded.soulseek_port == 50000
    assert loaded.soulseek_wait == 30
    assert loaded.soulseek_queue_auto == 45
    assert loaded.log_lines == 8


def test_source_order_ignores_unknown_and_appends_missing(app_dir_patched):
    config = _load_with(
        app_dir_patched, "source_order = youtube, emule ,bandcamp,youtube"
    )

    assert config.source_order == (
        "youtube",
        "bandcamp",
        "soulseek",
        "ytmusic",
        "soundcloud",
    )


def test_source_off_ignores_unknown(app_dir_patched):
    config = _load_with(app_dir_patched, "source_off = youtube, emule")
    assert config.source_off == ("youtube",)


def test_source_off_with_all_leaves_all_active(app_dir_patched):
    config = _load_with(
        app_dir_patched,
        "source_off = bandcamp,soundcloud,youtube,ytmusic,soulseek",
    )
    assert config.source_off == ()


@pytest.mark.parametrize(
    ("line", "field", "expected"),
    [
        ("soulseek_quality = mp3", "soulseek_quality", "flacPreferido"),
        ("soulseek_quality = cualquiera", "soulseek_quality", "cualquiera"),
        ("soulseek_port = abc", "soulseek_port", 2234),
        ("soulseek_port = 1023", "soulseek_port", 2234),
        ("soulseek_port = 65536", "soulseek_port", 2234),
        ("soulseek_port = 1024", "soulseek_port", 1024),
        ("soulseek_port = 65535", "soulseek_port", 65535),
        ("soulseek_wait = 29", "soulseek_wait", 180),
        ("soulseek_wait = x", "soulseek_wait", 180),
        ("soulseek_wait = 30", "soulseek_wait", 30),
        ("soulseek_queue_auto = x", "soulseek_queue_auto", 30),
        ("soulseek_queue_auto = -1", "soulseek_queue_auto", 30),
        ("soulseek_queue_auto = 0", "soulseek_queue_auto", 0),
        ("soulseek_queue_auto = 30", "soulseek_queue_auto", 30),
        ("soulseek_queue_auto = 120", "soulseek_queue_auto", 120),
        ("log_lines = x", "log_lines", 0),
        ("log_lines = -1", "log_lines", 0),
        ("log_lines = 0", "log_lines", 0),
        ("log_lines = 12", "log_lines", 12),
    ],
)
def test_soulseek_values_outside_range_use_default(
    app_dir_patched, line, field, expected
):
    assert getattr(_load_with(app_dir_patched, line), field) == expected


def test_soulseek_password_is_never_written_in_clear(app_dir_patched):
    path = app_dir_patched / "config.ini"
    config = default_config()
    config.soulseek_password = "clave-muy-secreta"

    save_config(config, path)

    text = path.read_text(encoding="utf-8")
    assert "clave-muy-secreta" not in text
    assert "soulseek_password = dpapi:" in text
    assert load_config(path).soulseek_password == "clave-muy-secreta"


def test_old_password_in_clear_is_read_and_encrypted_on_next_save(app_dir_patched):
    path = app_dir_patched / "config.ini"
    path.write_text("[joseante]\nsoulseek_password = antigua\n", encoding="utf-8")

    loaded = load_config(path)
    save_config(loaded, path)

    assert loaded.soulseek_password == "antigua"
    assert "antigua" not in path.read_text(encoding="utf-8")


def test_password_that_cannot_be_decrypted_is_emptied_with_a_notice(app_dir_patched):
    path = app_dir_patched / "config.ini"
    path.write_text("[joseante]\nsoulseek_password = dpapi:AAAA\n", encoding="utf-8")

    loaded = load_config(path)

    assert loaded.soulseek_password == ""
    assert "contraseña de Soulseek" in loaded.load_notice


def test_empty_password_stays_empty_on_disk(app_dir_patched):
    path = app_dir_patched / "config.ini"
    save_config(default_config(), path)
    assert "soulseek_password = \n" in path.read_text(encoding="utf-8")
