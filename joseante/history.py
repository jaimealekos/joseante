"""Historial de descargas: una línea JSON por trabajo terminado."""

import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit

HISTORY_FILE_NAME = "historial.jsonl"
MAX_ENTRIES = 500
VIEW_MAX = 200  # entradas que devuelve Api.history

TRACKING_PARAMS = frozenset(
    {"si", "feature", "fbclid", "igsh", "igshid", "ref", "s", "t"}
)


@dataclass(frozen=True)
class Entry:
    """Un trabajo terminado tal como queda en el historial."""

    date: str              # ISO local a minutos: 2026-12-04T11:47
    url: str
    key: str               # url_key(url), para reconocer el mismo enlace
    title: str
    kind: str              # "video" | "audio" | "music"
    paths: tuple[str, ...]
    folder: str


def _bare_host(host: str) -> str:
    host = host.lower()
    for prefix in ("www.", "m."):
        if host.startswith(prefix):
            return host[len(prefix):]
    return host


def _is_tracking(name: str) -> bool:
    return name.startswith("utm_") or name in TRACKING_PARAMS


def _filtered_query(query: str) -> str:
    pairs = [
        (name, value)
        for name, value in parse_qsl(query, keep_blank_values=True)
        if not _is_tracking(name)
    ]
    pairs.sort()
    return urlencode(pairs)


def url_key(url: str) -> str:
    """Clave estable del enlace: el mismo vídeo o página aunque cambie la URL."""
    parts = urlsplit(url.strip())
    # El puerto forma parte del sitio; el usuario y la contraseña, no.
    host = _bare_host(parts.netloc.rsplit("@", 1)[-1])

    if host in ("youtube.com", "music.youtube.com"):
        if parts.path == "/watch":
            video = dict(parse_qsl(parts.query)).get("v", "")
            if video:
                return f"youtube:{video}"
        if parts.path.startswith("/shorts/"):
            video = parts.path[len("/shorts/"):].split("/")[0]
            if video:
                return f"youtube:{video}"
        if parts.path == "/playlist":
            playlist = dict(parse_qsl(parts.query)).get("list", "")
            if playlist:
                return f"youtube-list:{playlist}"

    if host == "youtu.be":
        video = parts.path.lstrip("/").split("/")[0]
        if video:
            return f"youtube:{video}"

    path = parts.path.rstrip("/")
    query = _filtered_query(parts.query)
    key = host + path
    if query:
        key += "?" + query
    return key


def _entry_from_line(line: str) -> Entry | None:
    try:
        raw = json.loads(line)
    except json.JSONDecodeError:
        return None
    if not isinstance(raw, dict):
        return None
    try:
        paths = tuple(str(path) for path in raw["paths"])
        entry = Entry(
            date=str(raw["date"]),
            url=str(raw["url"]),
            key=str(raw["key"]),
            title=str(raw["title"]),
            kind=str(raw["kind"]),
            paths=paths,
            folder=str(raw["folder"]),
        )
    except (KeyError, TypeError):
        return None
    if entry.kind not in ("video", "audio", "music"):
        return None
    return entry


def _entry_line(entry: Entry) -> str:
    return json.dumps(
        {
            "date": entry.date,
            "url": entry.url,
            "key": entry.key,
            "title": entry.title,
            "kind": entry.kind,
            "paths": list(entry.paths),
            "folder": entry.folder,
        },
        ensure_ascii=False,
    )


def load(path: Path) -> tuple[list[Entry], int]:
    """Entradas de la más nueva a la más vieja y líneas ilegibles saltadas."""
    path = Path(path)
    if not path.exists():
        return [], 0
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    entries: list[Entry] = []
    bad = 0
    for line in lines:
        entry = _entry_from_line(line)
        if entry is None:
            bad += 1
            continue
        entries.append(entry)
    entries.reverse()
    return entries, bad


def _trim(path: Path) -> None:
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    if len(lines) <= MAX_ENTRIES:
        return
    kept = lines[-MAX_ENTRIES:]
    handle = tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        newline="\n",
        dir=path.parent,
        prefix=".historial-",
        delete=False,
    )
    try:
        with handle:
            for line in kept:
                handle.write(line + "\n")
        os.replace(handle.name, path)
    except OSError:
        try:
            os.unlink(handle.name)
        except OSError:
            pass
        raise


def add(path: Path, entry: Entry) -> None:
    """Añade una entrada y recorta el fichero a las últimas ``MAX_ENTRIES``."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(_entry_line(entry) + "\n")
    _trim(path)


def find(entries: list[Entry], url: str) -> Entry | None:
    """La entrada más nueva con la misma clave que ``url``."""
    key = url_key(url)
    matches = [entry for entry in entries if entry.key == key]
    if not matches:
        return None
    return max(matches, key=lambda entry: entry.date)
