import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
for sub in ("tools/mohs2", "tools/clip"):
    sys.path.insert(0, os.path.join(ROOT, sub))


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def _no_active_hair_preset_from_the_repo(tmp_path_factory, monkeypatch):
    """Активный образ причёски из настоящего character/hairstyles.json не должен влиять на тесты."""
    from tools.brain import hairstate
    monkeypatch.setattr(hairstate, "HAIRSTYLES", str(tmp_path_factory.mktemp("hs") / "hairstyles.json"))
