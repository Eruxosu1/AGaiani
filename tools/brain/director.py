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
import time
import urllib.error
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


def script_schema(emotions, gestures, max_say=MAX_SAY, max_actions=MAX_ACTIONS):
    """JSON-схема сценария для структурированного вывода Ollama (параметр format): модель физически не может написать
    неизвестное действие, эмоцию или жест. Без схемы слабая модель выдавала do=\"say\" и т. п. (живой прогон qwen2.5:7b)."""
    def act(do, **props):
        p = {"t": {"type": "number"}, "do": {"type": "string", "enum": [do]}, **props}
        return {"type": "object", "properties": p, "required": ["t", "do"] + [k for k in props]}
    return {
        "type": "object",
        "properties": {
            "say": {"type": "string", "maxLength": max_say},
            "actions": {"type": "array", "maxItems": max_actions, "items": {"anyOf": [
                act("emotion", name={"type": "string", "enum": list(emotions)}),
                act("gesture", name={"type": "string", "enum": list(gestures)}),
                act("look", mode={"type": "string", "enum": list(LOOK_MODES)}),
                act("pause", seconds={"type": "number"}),
            ]}},
        },
        "required": ["say", "actions"],
    }


_DO_ALIASES = {"expression": "emotion", "face": "emotion", "mood": "emotion", "feeling": "emotion",
               "animation": "gesture", "move": "gesture", "motion": "gesture", "gaze": "look", "wait": "pause", "delay": "pause"}
_SPEECH = {"say", "speak", "talk", "speech", "text", "voice", "dialogue", "line"}


def normalize_script(script):
    """Исправляет типичные промахи моделей до строгой проверки: другие имена полей (type/action -> do, time/start -> t, say в
    действиях: речь не действие), время строкой. Смысл не угадывается: неизвестные эмоции и жесты по-прежнему отклоняются."""
    if not isinstance(script, dict):
        return script
    out = {"say": next((script[k] for k in ("say", "text", "speech", "line", "reply") if isinstance(script.get(k), str)), "")}
    acts = script.get("actions", [])
    fixed = []
    for a in acts if isinstance(acts, list) else []:
        if not isinstance(a, dict):
            fixed.append(a)
            continue
        do = next((a[k] for k in ("do", "type", "action", "kind") if isinstance(a.get(k), str)), a.get("do"))
        if isinstance(do, str):
            do = _DO_ALIASES.get(do.strip().lower(), do.strip().lower())
        if do in _SPEECH:
            continue
        b = {"do": do}
        t = next((a[k] for k in ("t", "time", "start", "at", "timestamp") if k in a), None)
        if isinstance(t, str):
            try:
                t = float(t.replace(",", "."))
            except ValueError:
                pass
        if t is not None:
            b["t"] = t
        name = next((a[k] for k in ("name", "emotion", "gesture", "value") if isinstance(a.get(k), str)), None)
        if name is not None:
            b["name"] = name.strip().lower()
        for k in ("mode", "seconds"):
            if k in a:
                b[k] = a[k]
        fixed.append(b)
    out["actions"] = fixed
    return out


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


def ollama_backend(model="qwen2.5:7b", url="http://127.0.0.1:11434/api/generate", timeout=300, think=False, temperature=0.7,
                   keep_alive="5m"):
    """Бэкенд для локальной Ollama (stdlib, без зависимостей): функция (prompt, schema=None) -> текст ответа. Со схемой включается
    структурированный вывод; think=False выключает «размышления» у моделей qwen3 (иначе ответ может прийти пустым). Если сервер
    отклоняет параметр (HTTP 400), запрос повторяется проще: без think, затем с обычным format=json. Другой бэкенд: любая
    функция prompt -> str."""
    def post(body):
        req = urllib.request.Request(url, json.dumps(body).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))["response"]

    def call(prompt, schema=None):
        body = {"model": model, "prompt": prompt, "stream": False, "format": schema or "json", "think": think,
                "options": {"temperature": temperature}, "keep_alive": keep_alive}
        attempts = [body]
        no_think = {k: v for k, v in body.items() if k != "think"}
        attempts.append(no_think)
        if schema:
            attempts.append({**no_think, "format": "json"})
        err = None
        for b in attempts:
            try:
                return post(b)
            except urllib.error.HTTPError as e:
                if e.code != 400:
                    raise
                err = e
        raise err
    call.wants_schema = True
    call.model = model
    return call


PROMPT = """Ты режиссёр ИИ-ведущей Ани (взрослая, дружелюбная, SFW). Ответь ТОЛЬКО одним JSON-объектом, без пояснений.
Формат: {{"say": "реплика по-русски до {say_limit} символов", "actions": [ ... ]}}
Реплику произносит Аня вслух. В "say" только слова, которые она говорит. Действия лица и тела идут ТОЛЬКО в "actions".
Каждое действие содержит поле "do" и ровно одно из значений: "emotion", "gesture", "look", "pause" (не "say", не "speak"):
- {{"t": секунды, "do": "emotion", "name": одно из {emotions}}}
- {{"t": секунды, "do": "gesture", "name": одно из {gestures}}}
- {{"t": секунды, "do": "look", "mode": "camera" | "point" | "none"}}
- {{"t": секунды, "do": "pause", "seconds": число до 10}}
Время t не убывает и не больше длительности реплики (примерно 13 символов реплики в секунду). Не заканчивай паузой.
Не больше {max_actions} действий. Не придумывай других полей, эмоций и жестов, используй только перечисленные.
Пример ответа:
{{"say": "Привет! Смотрите, что у нас новенького.", "actions": [{{"t": 0.0, "do": "emotion", "name": "{ex_emotion}"}}, {{"t": 0.3, "do": "gesture", "name": "{ex_gesture}"}}, {{"t": 2.5, "do": "look", "mode": "camera"}}]}}
Тон: {persona}
Событие: {event}
"""


class Director:
    def __init__(self, backend, emotions, gestures, persona="энергичная, короткие фразы, без рекламных штампов", retries=2, say_limit=160):
        self.backend, self.emotions, self.gestures = backend, list(emotions), list(gestures)
        self.persona, self.retries, self.say_limit = persona, retries, say_limit
        self.last_raw = None

    def prompt(self, event):
        return PROMPT.format(say_limit=self.say_limit, max_actions=MAX_ACTIONS, emotions=self.emotions, gestures=self.gestures,
                             persona=self.persona, event=event,
                             ex_emotion="happy" if "happy" in self.emotions else self.emotions[0],
                             ex_gesture="wave" if "wave" in self.gestures else (self.gestures[0] if self.gestures else "wave"))

    def plan(self, event, use_schema=True):
        prompt = self.prompt(event)
        schema = script_schema(self.emotions, self.gestures) if use_schema and getattr(self.backend, "wants_schema", False) else None
        err = None
        for _ in range(self.retries + 1):
            fix = f"\nПрошлый ответ был отклонён: {err}. Верни исправленный JSON строго по формату." if err else ""
            self.last_raw = self.backend(prompt + fix, schema=schema) if getattr(self.backend, "wants_schema", False) else self.backend(prompt + fix)
            try:
                data = normalize_script(extract_json(self.last_raw))
                return fit_to_speech(validate_script(data, self.emotions, self.gestures))
            except ScriptError as e:
                err = str(e)
        raise ScriptError(f"модель не дала верный сценарий: {err}")


def _short(script):
    lines = [f'  say: {script["say"]}']
    for a in script["actions"]:
        arg = a.get("name") or a.get("mode") or a.get("seconds")
        lines.append(f"  {a['t']:>5.1f}  {a['do']}  {arg}")
    return "\n".join(lines)


def main(argv=None, backend=None, backend_factory=None):
    """Проверка режиссёра на реальной модели: python -m tools.brain.director "вышла новая фигурка"
    Сравнение моделей: --models qwen3:8b,gemma3:12b,llama3.1:8b"""
    import argparse
    from tools.brain import executor
    ap = argparse.ArgumentParser(description="Сценарий Ани от LLM (Ollama)")
    ap.add_argument("event", help="событие или текст для реакции")
    ap.add_argument("--model", default="qwen3:8b", help="по живому сравнению: qwen3:8b ответил за 25 с с осмысленными действиями")
    ap.add_argument("--models", default=None, help="сравнить несколько моделей через запятую (каждая загружается в видеопамять по очереди)")
    ap.add_argument("--no-schema", action="store_true", help="не передавать JSON-схему (обычный format=json)")
    ap.add_argument("--think", action="store_true", help="разрешить «размышления» моделям qwen3 (по умолчанию выключены)")
    ap.add_argument("--temperature", type=float, default=0.7)
    ap.add_argument("--debug", action="store_true", help="печатать сырой ответ модели")
    ap.add_argument("--gestures", default=None, help="через запятую; по умолчанию из character/anims.json")
    a = ap.parse_args(argv)
    gestures = a.gestures.split(",") if a.gestures else executor.gesture_names(executor.load_anims())
    emotions = list(executor.load_emotions())
    make = backend_factory or (lambda m: backend or ollama_backend(m, think=a.think, temperature=a.temperature,
                                                                      keep_alive="0" if a.models else "5m"))
    if not a.models:
        d = Director(make(a.model), emotions, gestures)
        try:
            print(json.dumps(d.plan(a.event, use_schema=not a.no_schema), ensure_ascii=False, indent=2))
        except ScriptError:
            if a.debug or d.last_raw is not None:
                print("Сырой ответ модели:\n" + str(d.last_raw))
            raise
        return
    rows = []
    for m in [x.strip() for x in a.models.split(",") if x.strip()]:
        d = Director(make(m), emotions, gestures)
        t0 = time.time()
        print(f"=== {m} ===")
        try:
            script = d.plan(a.event, use_schema=not a.no_schema)
            dt = time.time() - t0
            print(_short(script))
            rows.append((m, f"{dt:.1f} с", "ок", f"{len(script['say'])} символов, действий {len(script['actions'])}"))
        except (ScriptError, urllib.error.URLError, OSError, KeyError) as e:
            dt = time.time() - t0
            print(f"  ОШИБКА: {e}")
            if a.debug and d.last_raw is not None:
                print("  сырой ответ: " + str(d.last_raw)[:600])
            rows.append((m, f"{dt:.1f} с", "ошибка", str(e)[:80]))
    print("\n| Модель | Время | Итог | Подробности |\n|---|---|---|---|")
    for r in rows:
        print("| " + " | ".join(r) + " |")


if __name__ == "__main__":
    main()
