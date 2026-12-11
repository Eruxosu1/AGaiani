# -*- coding: utf-8 -*-
"""
Протокол AniBridge v1: описание команд, проверка аргументов, каталог для нейросети.

Транспорт: TCP 127.0.0.1:37201, одна строка = один JSON (NDJSON, в конце \n).
Запрос:  {"id": 1, "cmd": "set_mouth_open", "char": 0, "value": 0.6}
Ответ:   {"id": 1, "ok": true, "result": {...}}  или  {"id": 1, "ok": false, "error": "..."}

status команды:
  "core"    - реализована в плагине (C#, reflection); имена методов подтверждены отчётом probe_api (2026-12-03)
  "planned" - ещё не реализована в плагине; пока её умеет только mock_server.py, чтобы отлаживать «мозг» без игры
"""
PORT = 37201
VERSION = 1

_NUM = ("int", "float")


def _a(type_, required=False, doc="", **kw):
    d = {"type": type_, "required": required, "doc": doc}
    d.update(kw)
    return d


COMMANDS = {
    "ping": {"status": "core", "doc": "Проверка связи, версия плагина и Unity.", "args": {}},
    "introspect": {
        "status": "core",
        "doc": "Список методов, свойств и полей типа игры (для самообучения: что можно крутить).",
        "args": {
            "target": _a("str", True, "имя типа, например ChaControl, OCIChar, Studio.Studio"),
            "filter": _a("str", False, "подстрока в имени члена, без учёта регистра"),
            "limit": _a("int", False, "максимум записей (по умолчанию 200)", min=1, max=2000),
        },
    },
    "list_anims": {
        "status": "core",
        "doc": "Каталог анимаций Studio: группа, категория, номер, имя (то, что принимает set_anim).",
        "args": {"group": _a("int", False, min=0), "category": _a("int", False, min=0),
                 "limit": _a("int", False, min=1, max=50000)},
    },
    "render_sequence": {
        "status": "core",
        "doc": ("Запустить серию PNG с фиксированным шагом игрового времени 1/fps (Time.captureFramerate): перед кадром i "
                "выполняются команды plan[i], потом один шаг времени, потом съёмка. Кадры out_dir/NNNNN.png. Ответ сразу; прогресс: sequence_status."),
        "args": {"out_dir": _a("str", True), "fps": _a("int", True, min=1, max=120), "count": _a("int", True, min=1, max=3600),
                 "plan": _a("list", False, "список по кадрам: каждый элемент список команд {cmd, ...}"),
                 "start_index": _a("int", False, min=0), "preroll": _a("int", False, "шагов времени до первого кадра", min=0, max=600),
                 "pad": _a("int", False, min=1, max=8),
                 "width": _a("int", False, min=16, max=8192), "height": _a("int", False, min=16, max=8192),
                 "downscale": _a("int", False, min=1, max=4), "alpha": _a("bool", False), "alpha_mode": _a("str", False)},
    },
    "pose_snapshot": {
        "status": "core", "doc": "Запомнить текущую позу костей персонажа (для плавного перехода в следующую анимацию).",
        "args": {"char": _a("int", True, min=0)},
    },
    "pose_blend": {
        "status": "core",
        "doc": "Плавно подмешивать запомненную позу к новой анимации в течение frames шагов времени (после set_anim; только внутри render_sequence).",
        "args": {"char": _a("int", True, min=0), "frames": _a("int", True, min=1, max=240)},
    },
    "sequence_status": {
        "status": "core", "doc": "Прогресс серии render_sequence: running, done, total, error, seconds.", "args": {},
    },
    "sequence_cancel": {
        "status": "core", "doc": "Отменить идущую серию (время игры восстанавливается).", "args": {},
    },
    "anim_info": {
        "status": "core", "doc": "Состояние аниматора персонажа: длина и фаза текущей анимации, идёт ли переход.",
        "args": {"char": _a("int", True, min=0)},
    },
    "find_types": {
        "status": "core",
        "doc": "Найти типы во всех загруженных сборках по части имени (например ScreenshotManager).",
        "args": {"filter": _a("str", True), "limit": _a("int", False, min=1, max=1000)},
    },
    "introspect_path": {
        "status": "core",
        "doc": "Члены реального типа объекта по пути (studio:cameraCtrl, plugin:Screencap.ScreenshotManager, chactrl:0.fileStatus), с базовыми классами.",
        "args": {"path": _a("str", True, "studio:<член...>, char:<ключ>, chactrl:<ключ>"),
                 "filter": _a("str", False), "limit": _a("int", False, min=1, max=2000)},
    },
    "list_chars": {"status": "core", "doc": "Персонажи в сцене Studio (ключ, имя).", "args": {}},
    "chalist": {
        "status": "core",
        "doc": "Список ресурсов игры по категориям (ChaListControl): причёски, одежда и так далее, вместе с модами: [{category, category_no, id, name, info}]. filter: часть имени категории (по умолчанию hair).",
        "args": {"filter": _a("str", False), "limit": _a("int", False, min=1, max=20000)},
    },
    "get_member": {
        "status": "core",
        "doc": "Прочитать поле/свойство по пути, например path='chactrl:3.fileStatus.mouthPtn'.",
        "args": {"path": _a("str", True, "studio:..., plugin:<Тип>|член.путь, static:<Тип>|член.путь, char:<ключ> или chactrl:<ключ>, затем .члены через точку")},
    },
    "set_member": {
        "status": "core",
        "doc": "Записать поле/свойство по пути (числа, bool, строки).",
        "args": {"path": _a("str", True), "value": _a("any", True)},
    },
    "invoke": {
        "status": "core",
        "doc": "Вызвать метод по пути, например path='chactrl:3', method='ChangeMouthPtn', args=[2, true].",
        "args": {"path": _a("str", True), "method": _a("str", True), "args": _a("list", False)},
    },
    "get_state": {
        "status": "core",
        "doc": "Текущие шаблоны лица, открытие рта, моргание, взгляд и камера (для проверки и журнала).",
        "args": {"char": _a("int", True, min=0)},
    },
    "set_expression": {
        "status": "core",
        "doc": "Шаблоны лица: брови, глаза, рот (номера из игры).",
        "args": {"char": _a("int", True, min=0), "eyebrow": _a("int", False, min=0),
                 "eyes": _a("int", False, min=0), "mouth": _a("int", False, min=0)},
    },
    "set_mouth_open": {
        "status": "core",
        "doc": "Открытие рта 0..1 (для синхронизации с голосом).",
        "args": {"char": _a("int", True, min=0), "value": _a("float", True, min=0.0, max=1.0)},
    },
    "set_blink": {
        "status": "core", "doc": "Автоматическое моргание вкл/выкл.",
        "args": {"char": _a("int", True, min=0), "enabled": _a("bool", True)},
    },
    "set_look": {
        "status": "core", "doc": "Взгляд: номера шаблонов глаз и шеи Studio (какой номер = «в камеру», выясняет калибровка).",
        "args": {"char": _a("int", True, min=0), "eyes": _a("int", False, min=0), "neck": _a("int", False, min=0)},
    },
    "set_anim": {
        "status": "core", "doc": "Анимация персонажа (группа, категория, номер из списка Studio).",
        "args": {"char": _a("int", True, min=0), "group": _a("int", True, min=0),
                 "category": _a("int", True, min=0), "no": _a("int", True, min=0)},
    },
    "set_camera": {
        "status": "core", "doc": "Камера Studio: точка, на которую смотрит (target), углы (angle), расстояние до неё (distance), угол обзора.",
        "args": {"target": _a("list", True), "angle": _a("list", True), "distance": _a("float", True, min=0.0),
                 "fov": _a("float", False, min=5.0, max=120.0)},
    },
    "load_scene": {"status": "planned", "doc": "Загрузить сцену Studio по пути.",
                   "args": {"path": _a("str", True)}},
    "render_frame": {
        "status": "core",
        "doc": "Снять кадр PNG (как F11 у Screenshot Manager): размер и supersampling по умолчанию из его настроек, прозрачность по его режиму (composite). engine=builtin: запасной способ без прозрачности.",
        "args": {"path": _a("str", True), "width": _a("int", False, min=16, max=8192),
                 "height": _a("int", False, min=16, max=8192), "alpha": _a("bool", False),
                 "alpha_mode": _a("str", False, "режим Screenshot Manager, например composite или none"),
                 "downscale": _a("int", False, "supersampling, 1..4", min=1, max=4),
                 "engine": _a("str", False, choices=["screencap", "builtin"])},
    },
}


def _type_ok(spec, v):
    t = spec["type"]
    if t == "any":
        return True
    if t == "int":
        return isinstance(v, int) and not isinstance(v, bool)
    if t == "float":
        return isinstance(v, (int, float)) and not isinstance(v, bool)
    if t == "str":
        return isinstance(v, str)
    if t == "bool":
        return isinstance(v, bool)
    if t == "list":
        return isinstance(v, list)
    return False


def validate(cmd, args):
    """Возвращает список ошибок (пустой = всё в порядке)."""
    if cmd not in COMMANDS:
        return [f"неизвестная команда: {cmd}"]
    specs = COMMANDS[cmd]["args"]
    errs = []
    for name, spec in specs.items():
        if name not in args:
            if spec["required"]:
                errs.append(f"{cmd}: нет обязательного аргумента {name}")
            continue
        v = args[name]
        if not _type_ok(spec, v):
            errs.append(f"{cmd}.{name}: ожидался тип {spec['type']}, получено {type(v).__name__}")
            continue
        if spec["type"] in _NUM:
            if "min" in spec and v < spec["min"]:
                errs.append(f"{cmd}.{name}: {v} меньше {spec['min']}")
            if "max" in spec and v > spec["max"]:
                errs.append(f"{cmd}.{name}: {v} больше {spec['max']}")
        if "choices" in spec and v not in spec["choices"]:
            errs.append(f"{cmd}.{name}: допустимо {spec['choices']}")
    for name in args:
        if name not in specs:
            errs.append(f"{cmd}: лишний аргумент {name}")
    if cmd == "render_sequence" and isinstance(args.get("plan"), list):
        plan, count = args["plan"], args.get("count")
        if isinstance(count, int) and len(plan) > count:
            errs.append(f"render_sequence.plan: {len(plan)} кадров, а count={count}")
        for i, ops in enumerate(plan):
            if not isinstance(ops, list):
                errs.append(f"render_sequence.plan[{i}]: ожидался список команд")
                continue
            for op in ops:
                if not isinstance(op, dict) or "cmd" not in op:
                    errs.append(f"render_sequence.plan[{i}]: команда должна быть объектом с cmd")
                elif str(op["cmd"]).startswith("render_"):
                    errs.append(f"render_sequence.plan[{i}]: нельзя вызывать {op['cmd']}")
                else:
                    errs += [f"plan[{i}]: {e}" for e in validate(op["cmd"], {k: v for k, v in op.items() if k != "cmd"})]
    return errs


def catalog_text(only_status=None):
    """Короткое описание команд для промпта нейросети."""
    lines = []
    for name, c in COMMANDS.items():
        if only_status and c["status"] != only_status:
            continue
        a = ", ".join(f"{k}{'*' if s['required'] else ''}:{s['type']}" for k, s in c["args"].items())
        lines.append(f"- {name}({a}) [{c['status']}]: {c['doc']}")
    return "\n".join(lines)
