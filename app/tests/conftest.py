"""Aislamiento común de las pruebas: nunca se escribe en la carpeta de datos real."""

import pytest

from joseante import controller


@pytest.fixture(autouse=True)
def isolate_data_dir(tmp_path, monkeypatch):
    """El controller lee y escribe su historial en una carpeta temporal."""
    monkeypatch.setattr(controller, "data_dir", lambda: tmp_path)
