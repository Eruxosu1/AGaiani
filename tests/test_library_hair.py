# -*- coding: utf-8 -*-
"""Съёмка всей библиотеки должна сначала поставить активный образ причёски."""
from tools.brain import library


def test_library_applies_active_hair(monkeypatch):
    order = []

    class Fake:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(library, "AniClient", Fake)
    monkeypatch.setattr(library.hairstate, "ensure_active", lambda c: order.append("hair"))
    monkeypatch.setattr(library, "run", lambda *a, **k: order.append("shoot") or [])
    monkeypatch.setattr(library, "overview", lambda *a, **k: None)
    library.main([])
    assert order == ["hair", "shoot"]
