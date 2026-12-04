# -*- coding: utf-8 -*-
"""Режиссёр: нейросеть (LLM) превращает событие или текст в сценарий действий Ани (JSON).

Сценарий:
 {"say": "Привет! Смотрите новую фигурку.",
  "actions": [{"t": 0.0, "do": "emotion", "name": "happy"},
              {"t": 0.3, "do": "gesture", "name": "wave"},
              {"t": 2.0, "do": "look", "mode": "camera"}]}
LLM не вызывает команды игры напрямую: она выдаёт только этот сценарий, а executor.py проверяет его и
переводит в команды протокола. Так нейросеть не может сломать игру, а любой сценарий можно проверить и записать.
"""
import json
import re
import urllib.request

ACTIONS = {
    "emotion": {"name": "str"},
    "gesture": {"name": "str"},
    "look": {"mode": "str"},
    "pause": {"seconds": "num"},
}
LOOK_MODES = ("camera", "point", "none")
MAX_SAY = 400
MAX_ACTIONS = 24


class ScriptError(ValueError):
    pass


def validate_script(script, emotions, gestures):
    """Проверяет сценарий; возвращает очищенную копию или бросает ScriptError."""
    if not isinstance(script, dict):
        raise ScriptError("сценарий должен быть объектом")
    say = script.get("say", "")
    if not isinstance(say, str) or len(say) > MAX_SAY:
        raise ScriptError(f"say: строка не длиннее {MAX_SAY} символов")
    acts = script.get("actions", [])
    if not isinstance(acts, list) or len(acts) > MAX_ACTIONS:
        raise ScriptError(f"actions: список не длиннее {MAX_ACTIONS}")
    clean, last_t = [], 0.0
    for i, a in enumerate(acts):
        if not isinstance(a, dict) or a.get("do") not in ACTIONS:
            raise ScriptError(f"actions[{i}]: do должен быть одним из {list(ACTIONS)}")
        t = a.get("t", last_t)
        if isinstance(t, bool) or not isinstance(t, (int, float)) or t < 0 or t > 120:
            raise ScriptError(f"actions[{i}]: t от 0 до 120 секунд")
        if t < last_t:
            raise ScriptError(f"actions[{i}]: время должно не убывать")
        last_t = float(t)
        item = {"t": float(t), "do": a["do"]}
        do = a["do"]
        if do == "emotion":
            if a.get("name") not in emotions:
                raise ScriptError(f"actions[{i}]: эмоция {a.get('name')!r} неизвестна, есть {sorted(emotions)}")
            item["name"] = a["name"]
        elif do == "gesture":
            if a.get("name") not in gestures:
                raise ScriptError(f"actions[{i}]: жест {a.get('name')!r} неизвестен, есть {sorted(gestures)}")
            item["name"] = a["name"]
        elif do == "look":
            if a.get("mode") not in LOOK_MODES:
                raise ScriptError(f"actions[{i}]: look.mode из {LOOK_MODES}")
            item["mode"] = a["mode"]
        elif do == "pause":
            s = a.get("seconds")
            if isinstance(s, bool) or not isinstance(s, (int, float)) or not 0 <= s <= 10:
                raise ScriptError(f"actions[{i}]: pause.seconds от 0 до 10")
            item["seconds"] = float(s)
        clean.append(item)
    return {"say": say, "actions": clean}


CHARS_PER_SEC = 13.0   # средняя скорость русской речи диктора, символов в секунду


def speech_seconds(say):
    return max(1.5, len(say) / CHARS_PER_SEC)


def fit_to_speech(script):
    """Действия не должны выходить за длину реплики: лишняя пауза в конце убирается, время зажимается."""
    end = speech_seconds(script["say"])
    acts = [dict(a) for a in script["actions"]]
    while acts and acts[-1]["do"] == "pause":
        acts.pop()
    for a in acts:
        a["t"] = round(min(a["t"], end), 2)
    return {"say": script["say"], "actions": acts}


def extract_json(text):
    """Достаёт JSON-объект из ответа модели (убирает ```json и лишний текст вокруг)."""
    text = re.sub(r"```(?:json)?", "", text).strip()
    start = text.find("{")
    if start < 0:
        raise ScriptError("в ответе модели нет JSON")
    depth = 0
    for i in range(start, len(text)):
        if text[i] == "{":
            depth += 1
        elif text[i] == "}":
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(text[start:i + 1])
                except json.JSONDecodeError as e:
                    raise ScriptError(f"битый JSON: {e}")
    raise ScriptError("JSON не закрыт")


def ollama_backend(model="qwen2.5:7b", url="http://127.0.0.1:11434/api/generate", timeout=120):
    """Бэкенд для локальной Ollama (stdlib, без зависимостей). Другой бэкенд: любая функция prompt -> str."""
    def call(prompt):
        body = json.dumps({"model": model, "prompt": prompt, "stream": False, "format": "json"}).encode()
        req = urllib.request.Request(url, body, {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))["response"]
    return call


PROMPT = """Ты режиссёр ИИ-ведущей Ани (взрослая, дружелюбная, SFW). Ответь ТОЛЬКО одним JSON-объектом, без пояснений.
Формат: {{"say": "реплика по-русски до {max_say} символов", "actions": [ ... ]}}
Действия (поле do):
- {{"t": секунды, "do": "emotion", "name": одно из {emotions}}}
- {{"t": секунды, "do": "gesture", "name": одно из {gestures}}}
- {{"t": секунды, "do": "look", "mode": "camera" | "point" | "none"}}
- {{"t": секунды, "do": "pause", "seconds": число до 10}}
Время t не убывает и не больше длительности реплики (примерно 13 символов реплики в секунду). Не заканчивай паузой. Не больше {max_actions} действий. Не придумывай других полей.
Тон: {persona}
Событие: {event}
"""


class Director:
    def __init__(self, backend, emotions, gestures, persona="энергичная, короткие фразы, без рекламных штампов", retries=1):
        self.backend, self.emotions, self.gestures = backend, list(emotions), list(gestures)
        self.persona, self.retries = persona, retries

    def plan(self, event):
        prompt = PROMPT.format(max_say=MAX_SAY, max_actions=MAX_ACTIONS, emotions=self.emotions,
                               gestures=self.gestures, persona=self.persona, event=event)
        err = None
        for _ in range(self.retries + 1):
            fix = f"\nПрошлый ответ был отклонён: {err}. Исправь." if err else ""
            try:
                return fit_to_speech(validate_script(extract_json(self.backend(prompt + fix)), self.emotions, self.gestures))
            except ScriptError as e:
                err = str(e)
        raise ScriptError(f"модель не дала верный сценарий: {err}")


def main(argv=None, backend=None):
    """Проверка режиссёра на реальной модели: python -m tools.brain.director "вышла новая фигурка" """
    import argparse
    from tools.brain import executor
    ap = argparse.ArgumentParser(description="Сценарий Ани от LLM (Ollama)")
    ap.add_argument("event", help="событие или текст для реакции")
    ap.add_argument("--model", default="qwen2.5:7b")
    ap.add_argument("--gestures", default=None, help="через запятую; по умолчанию из character/anims.json")
    a = ap.parse_args(argv)
    gestures = a.gestures.split(",") if a.gestures else executor.gesture_names(executor.load_anims())
    d = Director(backend or ollama_backend(a.model), list(executor.load_emotions()), gestures)
    print(json.dumps(d.plan(a.event), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
