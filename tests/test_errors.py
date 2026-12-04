"""Pruebas de los consejos de error: primera regla que case, sin red."""

import pytest

from joseante.errors import Advice, explain


@pytest.mark.parametrize(
    ("message", "text", "action"),
    [
        ("Sign in to confirm you're not a bot", "pide iniciar sesión", "login"),
        ("This video is members-only", "solo para miembros", "login"),
        ("Join this channel to get access", "solo para miembros", "login"),
        ("Video unavailable", "ya no existe", ""),
        ("This video has been removed", "ya no existe", ""),
        ("This video is no longer available", "ya no existe", ""),
        ("Not available in your country", "bloqueado en tu país", ""),
        ("The uploader has geo restricted it", "bloqueado en tu país", ""),
        ("Premieres in 2 hours", "aún no ha empezado", ""),
        ("This live event will begin soon", "aún no ha empezado", ""),
        ("Contenido con DRM", "protegido con DRM", ""),
        ("HTTP Error 429: Too Many Requests", "demasiadas peticiones", "retry"),
        ("Unsupported URL: example", "web no compatible", ""),
        ("Requested format is not available", "la web ha cambiado", "update"),
        ("Unable to extract initial data", "la web ha cambiado", "update"),
        ("Connection reset by peer", "sin conexión", "retry"),
        ("Unable to download webpage", "sin conexión", "retry"),
        ("No space left on device", "disco lleno", ""),
        ("Permission denied", "sin permiso en la carpeta", ""),
        ("algo raro", "error", ""),
    ],
)
def test_explain_recognises_each_case(message, text, action):
    advice = explain(message)

    assert advice.text == text
    assert advice.action == action
    if text == "error":
        assert advice.hint == ""
    else:
        assert advice.hint


def test_case_does_not_matter():
    assert explain("VIDEO UNAVAILABLE").text == "ya no existe"


def test_the_first_rule_wins():
    advice = explain("Sign in to confirm you're not a bot; Video unavailable")

    assert advice.text == "pide iniciar sesión"
    assert advice.action == "login"


def test_drm_must_be_a_word():
    assert explain("drmático").text == "error"


def test_advice_is_frozen():
    advice = Advice("estado", "pista", "")
    with pytest.raises(Exception):
        advice.text = "otro"


# Mensajes reales de yt-dlp (comprobados en vivo el 2026-12-04).
def test_real_unavailable_video_is_gone():
    message = ("descarga fallida con cookies (none): yt-dlp falló con código 1: "
               "ERROR: [youtube] aaaaaaaaaaa: This video is unavailable")
    assert explain(message).text == "ya no existe"


def test_real_404_is_not_found_and_not_a_network_problem():
    message = ("descarga fallida con cookies (none): yt-dlp falló con código 1: "
               "ERROR: [generic] nada: Unable to download webpage: HTTP Error 404: Not Found "
               "(caused by <HTTPError 404: Not Found>)")
    advice = explain(message)
    assert (advice.text, advice.action) == ("no se encuentra", "")
