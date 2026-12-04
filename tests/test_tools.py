"""Pruebas de herramientas: instalación, actualización y PATH, sin red."""

import io
import json
import os
import zipfile
from datetime import datetime, timedelta, timezone

from joseante import tools

NOW = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
RECENT = (NOW - timedelta(hours=1)).isoformat()
OLD = (NOW - timedelta(hours=48)).isoformat()
YTDLP_TAG = "2026.11.23"
FFMPEG_VERSION = "9.1"
DENO_TAG = "v2.5.0"

YTDLP_URL = tools.YTDLP_DOWNLOAD_URL.format(version=YTDLP_TAG)
DENO_URL = tools.DENO_DOWNLOAD_URL.format(version=DENO_TAG)


def make_zip(members):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as bundle:
        for name, content in members.items():
            bundle.writestr(name, content)
    return buffer.getvalue()


def ffmpeg_zip(*, with_ffprobe=True):
    members = {"ffmpeg-9.1-full_build/bin/ffmpeg.exe": b"NEW-FFMPEG"}
    if with_ffprobe:
        members["ffmpeg-9.1-full_build/bin/ffprobe.exe"] = b"NEW-FFPROBE"
    return make_zip(members)


DENO_ZIP = make_zip({"deno-2.5.0/deno.exe": b"NEW-DENO"})


class FakeHttp:
    """Sirve versiones y descargas de la tabla; registra cada URL pedida."""

    def __init__(self, *, ffmpeg_archive=None):
        self.calls = []
        self.raises = {}
        self.versions = {
            tools.YTDLP_VERSION_URL: json.dumps({"tag_name": YTDLP_TAG}).encode(),
            tools.FFMPEG_VERSION_URL: (FFMPEG_VERSION + "\n").encode(),
            tools.DENO_VERSION_URL: json.dumps({"tag_name": DENO_TAG}).encode(),
        }
        self.downloads = {
            YTDLP_URL: b"NEW-YTDLP",
            tools.FFMPEG_DOWNLOAD_URL: ffmpeg_archive or ffmpeg_zip(),
            DENO_URL: DENO_ZIP,
        }

    def __call__(self, url):
        self.calls.append(url)
        if url in self.raises:
            raise OSError(self.raises[url])
        if url in self.versions:
            return self.versions[url]
        if url in self.downloads:
            return self.downloads[url]
        raise AssertionError(f"URL inesperada: {url}")

    def downloads_made(self):
        return [url for url in self.calls if url in self.downloads]


def write_state(folder, versions, checked):
    (folder / tools.STATE_FILE_NAME).write_text(
        json.dumps({"versions": versions, "checked": checked}), encoding="utf-8"
    )


def read_state(folder):
    return json.loads((folder / tools.STATE_FILE_NAME).read_text(encoding="utf-8"))


def write_files(folder, files):
    folder.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (folder / name).write_bytes(content)


def current_versions():
    return {"yt-dlp": YTDLP_TAG, "ffmpeg": FFMPEG_VERSION, "deno": DENO_TAG}


def collect():
    messages = []

    def on_message(text, level):
        messages.append((text, level))

    return messages, on_message


def temp_files(folder):
    return sorted(path.name for path in folder.glob("*.new"))


def test_empty_folder_installs_everything_and_returns_true(tmp_path):
    """Carpeta vacía → las tres, estado y True."""
    folder = tmp_path / "tools"
    fake = FakeHttp()
    messages, on_message = collect()

    assert tools.ensure_tools(folder, on_message, now=NOW, http_get=fake).ok is True

    assert (folder / "yt-dlp.exe").read_bytes() == b"NEW-YTDLP"
    assert (folder / "ffmpeg.exe").read_bytes() == b"NEW-FFMPEG"
    assert (folder / "ffprobe.exe").read_bytes() == b"NEW-FFPROBE"
    assert (folder / "deno.exe").read_bytes() == b"NEW-DENO"
    state = read_state(folder)
    assert state["versions"] == current_versions()
    assert state["checked"] == NOW.isoformat()
    assert temp_files(folder) == []
    assert any(
        text == "Instalando yt-dlp 2026.11.23…" and level == "info"
        for text, level in messages
    )


def test_recent_check_makes_no_requests(tmp_path):
    """Todo presente y checked reciente → ninguna petición."""
    folder = tmp_path / "tools"
    write_files(
        folder,
        {
            "yt-dlp.exe": b"OLD-YTDLP",
            "ffmpeg.exe": b"OLD-FFMPEG",
            "ffprobe.exe": b"OLD-FFPROBE",
            "deno.exe": b"OLD-DENO",
        },
    )
    write_state(folder, current_versions(), RECENT)
    fake = FakeHttp()
    messages, on_message = collect()

    assert tools.ensure_tools(folder, on_message, now=NOW, http_get=fake).ok is True
    assert fake.calls == []


def test_old_check_same_versions_only_asks_for_them(tmp_path):
    """Checked viejo y misma versión → solo las tres consultas."""
    folder = tmp_path / "tools"
    write_files(
        folder,
        {
            "yt-dlp.exe": b"OLD-YTDLP",
            "ffmpeg.exe": b"OLD-FFMPEG",
            "ffprobe.exe": b"OLD-FFPROBE",
            "deno.exe": b"OLD-DENO",
        },
    )
    write_state(folder, current_versions(), OLD)
    fake = FakeHttp()
    messages, on_message = collect()

    assert tools.ensure_tools(folder, on_message, now=NOW, http_get=fake).ok is True
    assert fake.calls == [
        tools.YTDLP_VERSION_URL,
        tools.FFMPEG_VERSION_URL,
        tools.DENO_VERSION_URL,
    ]
    assert fake.downloads_made() == []
    assert read_state(folder)["checked"] == NOW.isoformat()
    assert messages == []


def test_new_ffmpeg_replaces_both_files_and_keeps_old(tmp_path):
    """Versión nueva de ffmpeg → sustituye y deja .old."""
    folder = tmp_path / "tools"
    write_files(
        folder,
        {
            "yt-dlp.exe": b"OLD-YTDLP",
            "ffmpeg.exe": b"OLD-FFMPEG",
            "ffprobe.exe": b"OLD-FFPROBE",
            "deno.exe": b"OLD-DENO",
        },
    )
    write_state(
        folder,
        {"yt-dlp": YTDLP_TAG, "ffmpeg": "8.0", "deno": DENO_TAG},
        OLD,
    )
    fake = FakeHttp()
    messages, on_message = collect()

    assert tools.ensure_tools(folder, on_message, now=NOW, http_get=fake).ok is True

    assert (folder / "ffmpeg.exe").read_bytes() == b"NEW-FFMPEG"
    assert (folder / "ffprobe.exe").read_bytes() == b"NEW-FFPROBE"
    assert (folder / "ffmpeg.exe.old").read_bytes() == b"OLD-FFMPEG"
    assert (folder / "ffprobe.exe.old").read_bytes() == b"OLD-FFPROBE"
    state = read_state(folder)
    assert state["versions"]["ffmpeg"] == FFMPEG_VERSION
    assert state["versions"]["yt-dlp"] == YTDLP_TAG
    assert state["checked"] == NOW.isoformat()
    texts = [text for text, _level in messages]
    assert "Actualizando ffmpeg a 9.1…" in texts
    assert "ffmpeg actualizado a 9.1." in texts


def test_deno_network_failure_does_not_stop_the_others(tmp_path):
    """Falla deno → los demás se instalan, error y checked intacto."""
    folder = tmp_path / "tools"
    fake = FakeHttp()
    fake.raises[tools.DENO_VERSION_URL] = "sin red"
    messages, on_message = collect()

    assert tools.ensure_tools(folder, on_message, now=NOW, http_get=fake).ok is False

    assert (folder / "yt-dlp.exe").is_file()
    assert (folder / "ffmpeg.exe").is_file()
    assert not (folder / "deno.exe").exists()
    state = read_state(folder)
    assert state["versions"] == {"yt-dlp": YTDLP_TAG, "ffmpeg": FFMPEG_VERSION}
    assert state["checked"] == ""
    errors = [text for text, level in messages if level == "error"]
    assert len(errors) == 1
    assert "deno" in errors[0]
    assert "próximo arranque" in errors[0]


def test_zip_without_ffprobe_leaves_the_previous_ffmpeg(tmp_path):
    """Zip sin ffprobe → error, sin .new y ffmpeg intacto."""
    folder = tmp_path / "tools"
    write_files(
        folder,
        {
            "yt-dlp.exe": b"OLD-YTDLP",
            "ffmpeg.exe": b"OLD-FFMPEG",
            "deno.exe": b"OLD-DENO",
        },
    )
    write_state(folder, current_versions(), RECENT)
    fake = FakeHttp(ffmpeg_archive=ffmpeg_zip(with_ffprobe=False))
    messages, on_message = collect()

    assert tools.ensure_tools(folder, on_message, now=NOW, http_get=fake).ok is False

    assert (folder / "ffmpeg.exe").read_bytes() == b"OLD-FFMPEG"
    assert not (folder / "ffprobe.exe").exists()
    assert temp_files(folder) == []
    assert any("ffmpeg" in text and level == "error" for text, level in messages)


def test_missing_ffprobe_reinstalls_ffmpeg_even_with_recent_check(tmp_path):
    """Falta solo ffprobe → reinstala ffmpeg sin esperar."""
    folder = tmp_path / "tools"
    write_files(
        folder,
        {
            "yt-dlp.exe": b"OLD-YTDLP",
            "ffmpeg.exe": b"OLD-FFMPEG",
            "deno.exe": b"OLD-DENO",
        },
    )
    write_state(folder, current_versions(), RECENT)
    fake = FakeHttp()
    messages, on_message = collect()

    assert tools.ensure_tools(folder, on_message, now=NOW, http_get=fake).ok is True

    assert (folder / "ffmpeg.exe").read_bytes() == b"NEW-FFMPEG"
    assert (folder / "ffprobe.exe").read_bytes() == b"NEW-FFPROBE"
    assert fake.calls == [tools.FFMPEG_VERSION_URL, tools.FFMPEG_DOWNLOAD_URL]


def test_corrupt_state_warns_and_is_treated_as_empty(tmp_path):
    """Herramientas.json corrupto → aviso y se trata como vacío."""
    folder = tmp_path / "tools"
    write_files(
        folder,
        {
            "yt-dlp.exe": b"OLD-YTDLP",
            "ffmpeg.exe": b"OLD-FFMPEG",
            "ffprobe.exe": b"OLD-FFPROBE",
            "deno.exe": b"OLD-DENO",
        },
    )
    (folder / tools.STATE_FILE_NAME).write_text("esto no es json", encoding="utf-8")
    fake = FakeHttp()
    messages, on_message = collect()

    assert tools.ensure_tools(folder, on_message, now=NOW, http_get=fake).ok is True

    assert any(level == "warn" and "corrupto" in text for text, level in messages)
    assert read_state(folder)["versions"] == current_versions()


def test_prepend_to_path_puts_the_folder_first_only_once(tmp_path, monkeypatch):
    """Dos llamadas dejan una sola carpeta al principio del PATH."""
    folder = tmp_path / "bin"
    monkeypatch.setenv("PATH", os.pathsep.join(["C:\\uno", "C:\\dos"]))

    tools.prepend_to_path(folder)
    tools.prepend_to_path(folder)

    entries = os.environ["PATH"].split(os.pathsep)
    assert entries[0] == str(folder)
    assert sum(os.path.normcase(entry) == os.path.normcase(str(folder)) for entry in entries) == 1
    assert entries[1:] == ["C:\\uno", "C:\\dos"]


def test_prepend_to_path_moves_an_existing_entry_to_the_front(tmp_path, monkeypatch):
    """Una carpeta que ya estaba en medio queda una sola vez y la primera."""
    folder = tmp_path / "bin"
    monkeypatch.setenv(
        "PATH", os.pathsep.join(["C:\\uno", str(folder), "C:\\dos"])
    )

    tools.prepend_to_path(folder)

    entries = os.environ["PATH"].split(os.pathsep)
    assert entries == [str(folder), "C:\\uno", "C:\\dos"]


def test_result_lists_every_failed_tool(tmp_path):
    """El resultado lleva el nombre y el error de cada herramienta que falla."""
    folder = tmp_path / "tools"
    fake = FakeHttp()
    fake.raises[tools.DENO_VERSION_URL] = "sin red"
    fake.raises[tools.FFMPEG_VERSION_URL] = "servidor caído"
    messages, on_message = collect()

    result = tools.ensure_tools(folder, on_message, now=NOW, http_get=fake)

    assert result.ok is False
    assert result.failures == (("ffmpeg", "servidor caído"), ("deno", "sin red"))
