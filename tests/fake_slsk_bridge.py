"""Puente de Soulseek falso para las pruebas de `joseante.soulseek`.

Uso: ``python fake_slsk_bridge.py <escenario> <registro>``. Habla el protocolo de
``slskpuente/main.go`` sin red y anota en ``<registro>`` cada arranque y
cada orden recibida, una línea JSON por entrada.

Escenarios: ``normal``, ``credentials``, ``leak`` (escribe la contraseña en stderr
y muere), ``kick``, ``state`` (un cambio de estado que no expulsa), ``swap`` (responde dos búsquedas en orden inverso), ``die``
(muere al recibir la segunda orden pendiente), ``busy2`` (dos ``busy`` y luego
responde), ``busyall``, ``silent`` (no responde a las búsquedas), ``gate`` (la
descarga espera a que exista ``<registro>.gate``), ``reject``, ``hold`` (la descarga
espera a ``cancel``), ``noquit`` (ignora ``quit``).
"""

import json
import os
import sys
import time
from pathlib import Path

DEATH_EXIT_CODE = 3
GATE_POLL_SECONDS = 0.01
TOTAL_BYTES = 1000


def emit(message: dict) -> None:
    """Escribe una línea del protocolo en stdout."""
    sys.stdout.write(json.dumps(message, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def fail(request_id: int, code: str, text: str) -> None:
    """Responde un error del protocolo."""
    emit({"id": request_id, "ok": False, "code": code, "error": text})


def progress(request_id: int, phase: str, done: int) -> None:
    """Emite un evento de progreso de descarga."""
    emit(
        {
            "id": request_id,
            "event": "progress",
            "phase": phase,
            "bytes": done,
            "total": TOTAL_BYTES,
            "speed": 100,
            "place": 2,
            "wait": "cola",
        }
    )


def die(message: str) -> None:
    """Termina de golpe dejando `message` en stderr."""
    sys.stderr.write(message + "\n")
    sys.stderr.flush()
    os._exit(DEATH_EXIT_CODE)


def search_reply(request: dict) -> dict:
    """Respuesta correcta a una búsqueda; con variantes, envía tres consultas."""
    query = request["query"]
    sent = [query, f"{query} b", f"{query} c"] if request.get("variants") else [query]
    return {
        "id": request["id"],
        "ok": True,
        "responses": 1,
        "sent": sent,
        "sources": [{"usuario": "u", "carpeta": query}],
    }


class Bridge:
    """Estado de un proceso de puente falso."""

    def __init__(self, scenario: str, log_path: str):
        self.scenario = scenario
        self.log_path = log_path
        self.held: list[dict] = []
        self.busy_left = 2 if scenario == "busy2" else 0

    def log(self, entry: dict) -> None:
        with open(self.log_path, "a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False) + "\n")

    def connect(self, request: dict) -> None:
        if self.scenario == "silent_connect":
            return
        if self.scenario == "credentials":
            fail(request["id"], "credentials", "Usuario o contraseña rechazados.")
        elif self.scenario == "leak":
            die(f"fallo con la clave {request['password']}")
        else:
            emit({"id": request["id"], "ok": True, "port": request["port"]})
            if self.scenario == "kick":
                emit({"event": "state", "state": "expulsado", "error": "pulsa Conectar"})
            elif self.scenario == "state":
                emit({"event": "state", "state": "reconectando", "error": ""})

    def search(self, request: dict) -> None:
        if self.scenario == "silent":
            return
        if self.scenario == "die":
            self.hold_or_die(request)
        elif self.scenario == "swap":
            self.held.append(request)
            if len(self.held) == 2:
                for held in reversed(self.held):
                    emit(search_reply(held))
        elif self.scenario == "busyall" or self.busy_left > 0:
            self.busy_left -= 1
            fail(request["id"], "busy", "Demasiadas búsquedas.")
        else:
            emit(search_reply(request))

    def hold_or_die(self, request: dict) -> None:
        self.held.append(request)
        if len(self.held) == 2:
            die("motor roto: panic en la sesión")

    def download(self, request: dict) -> None:
        request_id = request["id"]
        if self.scenario == "die":
            self.hold_or_die(request)
            return
        progress(request_id, "en-curso", 500)
        if self.scenario == "reject":
            fail(request_id, "rejected", "El otro usuario rechazó la descarga.")
        elif self.scenario == "gate":
            while not Path(self.log_path + ".gate").exists():
                time.sleep(GATE_POLL_SECONDS)
            emit({"id": request_id, "ok": True, "path": request["local"], "bytes": TOTAL_BYTES})

    def cancel(self, request: dict) -> None:
        emit({"id": request["id"], "ok": True})
        fail(request["target"], "cancelled", "Descarga cancelada.")

    def quit(self, request: dict) -> None:
        if self.scenario == "noquit":
            return
        emit({"id": request["id"], "ok": True})
        sys.exit(0)

    def run(self) -> None:
        self.log({"op": "start"})
        handlers = {
            "connect": self.connect,
            "search": self.search,
            "download": self.download,
            "cancel": self.cancel,
            "quit": self.quit,
        }
        for line in sys.stdin:
            request = json.loads(line)
            self.log(request)
            handlers[request["op"]](request)


def main() -> None:
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    Bridge(sys.argv[1], sys.argv[2]).run()


if __name__ == "__main__":
    main()
