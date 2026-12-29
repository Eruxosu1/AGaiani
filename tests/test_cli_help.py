# -*- coding: utf-8 -*-
"""Справка --help должна собираться у всех команд (одиночный % в подсказке роняет запуск на Python 3.14)."""
import glob
import os
import runpy

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _modules():
    for p in sorted(glob.glob(os.path.join(ROOT, "tools", "*", "*.py"))):
        with open(p, encoding="utf-8") as f:
            if "ArgumentParser(" in f.read():
                yield os.path.relpath(p, ROOT)[:-3].replace(os.sep, ".")


@pytest.mark.parametrize("name", list(_modules()))
def test_help(name, monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", [name, "--help"])
    with pytest.raises(SystemExit) as e:
        runpy.run_module(name, run_name="__main__")
    assert e.value.code == 0
