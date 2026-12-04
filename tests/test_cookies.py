"""Pruebas del módulo cookies: sesiones propias y cookies de Firefox."""

import http.cookiejar
from pathlib import Path

import pytest

from joseante import cookies as cookies_module
from joseante.cookies import (
    CookieRecord,
    CookieSource,
    SITES,
    cookie_source,
    firefox_available,
    login_required,
    site_for,
    write_netscape_cookies,
)


def test_cookie_source_file_returns_cookies_argument():
    source = CookieSource("file", "C:/x/cookies.txt")

    assert source.ytdlp_args() == ["--cookies", "C:/x/cookies.txt"]


def test_cookie_source_browser_returns_firefox_arguments():
    assert CookieSource("browser", "").ytdlp_args() == [
        "--cookies-from-browser",
        "firefox",
    ]


def test_cookie_source_none_returns_no_arguments():
    assert CookieSource("none", "").ytdlp_args() == []


def test_write_netscape_cookies_has_header_and_seven_fields(tmp_path):
    records = [
        CookieRecord(".youtube.com", "/", True, 1893456000, "SID", "abc"),
        CookieRecord("www.youtube.com", "/", False, 0, "PREF", "xyz"),
    ]
    dest = tmp_path / "cookies.txt"

    write_netscape_cookies(records, dest)

    lines = dest.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "# Netscape HTTP Cookie File"
    assert len(lines) == 3
    assert lines[1].split("\t") == [
        ".youtube.com",
        "TRUE",
        "/",
        "TRUE",
        "1893456000",
        "SID",
        "abc",
    ]
    assert lines[2].split("\t")[1] == "FALSE"
    assert lines[2].split("\t")[3] == "FALSE"


def test_write_netscape_cookies_is_reloadable_by_mozilla_jar(tmp_path):
    records = [
        CookieRecord(".youtube.com", "/", True, 1893456000, "SID", "abc"),
        CookieRecord("www.youtube.com", "/", False, 0, "PREF", "xyz"),
    ]
    dest = tmp_path / "cookies.txt"

    write_netscape_cookies(records, dest)

    jar = http.cookiejar.MozillaCookieJar(str(dest))
    jar.load(ignore_discard=True, ignore_expires=True)
    assert {cookie.name for cookie in jar} == {"SID", "PREF"}


def test_write_netscape_cookies_wraps_oserror(tmp_path):
    dest = tmp_path / "sub" / "cookies.txt"

    with pytest.raises(cookies_module.CookieError, match="cookies.txt"):
        write_netscape_cookies([], dest)


# --- Sitios ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("url", "key"),
    [
        ("https://youtu.be/x", "youtube"),
        ("https://www.youtube.com/watch?v=x", "youtube"),
        ("https://x.com/u/status/1", "x"),
        ("https://twitter.com/u/status/1", "x"),
        ("https://www.instagram.com/p/abc", "instagram"),
        ("https://vimeo.com/123", "vimeo"),
        ("https://www.twitch.tv/canal", "twitch"),
    ],
)
def test_site_for_recognises_known_hosts(url, key):
    site = site_for(url)

    assert site is not None
    assert site.key == key


def test_site_for_returns_none_for_unknown_host():
    assert site_for("https://ejemplo.com/video") is None


def test_sites_have_login_and_cookie_urls():
    for site in SITES:
        assert site.login_url.startswith("https://")
        assert site.cookie_urls
        assert site.hosts


# --- Origen de cookies -------------------------------------------------------


def test_cookie_source_with_records_writes_file(tmp_path):
    dest = tmp_path / "cookies.txt"
    records = [CookieRecord(".youtube.com", "/", True, 0, "SID", "abc")]

    source = cookie_source("https://www.youtube.com/watch?v=x", records, dest)

    assert source == CookieSource("file", str(dest.resolve()))
    assert dest.exists()


def test_cookie_source_ignores_guest_cookies_without_session(monkeypatch, tmp_path):
    monkeypatch.setattr(cookies_module, "firefox_available", lambda: False)
    records = [CookieRecord(".youtube.com", "/", False, 0, "PREF", "invitado")]

    source = cookie_source(
        "https://www.youtube.com/watch?v=x", records, tmp_path / "cookies.txt"
    )

    assert source == CookieSource("none", "")
    assert not (tmp_path / "cookies.txt").exists()


def test_cookie_source_without_records_uses_firefox(monkeypatch):
    monkeypatch.setattr(cookies_module, "firefox_available", lambda: True)

    assert cookie_source("https://x.com", [], Path("cookies.txt")) == CookieSource(
        "browser", ""
    )


def test_cookie_source_without_records_or_firefox_is_none(monkeypatch):
    monkeypatch.setattr(cookies_module, "firefox_available", lambda: False)

    assert cookie_source("https://x.com", [], Path("cookies.txt")) == CookieSource(
        "none", ""
    )


def test_firefox_available_checks_profiles_ini(monkeypatch, tmp_path):
    monkeypatch.setenv("APPDATA", str(tmp_path))

    assert firefox_available() is False

    profiles = tmp_path / "Mozilla" / "Firefox" / "profiles.ini"
    profiles.parent.mkdir(parents=True)
    profiles.write_text("[Profile0]\n", encoding="utf-8")

    assert firefox_available() is True


# --- Detección de errores de sesión -----------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Sign in to confirm you're not a bot",
        "Sign in to view this video",
        "Login required",
        "This video requires authentication",
        "This video is only available for registered users",
        "Please confirm your age",
        "age-restricted content",
        "Use --cookies to pass cookies",
        "NSFW content",
        "Private video",
    ],
)
def test_login_required_recognises_texts(text):
    assert login_required(text) is True


def test_login_required_ignores_other_errors():
    assert login_required("HTTP Error 403: Forbidden") is False
