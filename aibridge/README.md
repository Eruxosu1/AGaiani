# AniBridge: плагин для Studio (этап D)

Статус: **версия 0.1, код написан, но не собирался и не запускался** (в среде разработки нет .NET и игры). Первая сборка покажет, нужны ли правки. Протокол и замысел: `docs/09_AUTONOMY.md`.

## Что умеет 0.1
Локальный TCP-сервер (127.0.0.1:37201, по строке JSON на команду). Работает через отражение (reflection), без ссылки на `Assembly-CSharp`, поэтому не зависит от версии игры:
- `ping`: версия плагина и Unity;
- `introspect`: список методов, свойств и полей любого типа игры (`ChaControl`, `OCIChar`, ...);
- `list_chars`: персонажи в сцене Studio;
- `pose_snapshot`, `pose_blend`: плавный переход между анимациями (запомнить позу костей, подмешивать её в новую);
- `get_member`, `set_member`, `invoke`: чтение, запись и вызов методов у персонажа по пути (`chactrl:<ключ>.член`).
Команды с пометкой `planned` в `tools/bridge/protocol.py` (рот, выражение, камера, съёмка кадра) добавляются после того, как `probe_api.py` покажет реальные имена в игре.

Безопасность: порт слушает только 127.0.0.1; прямой доступ (`get_member`, `set_member`, `invoke`) можно выключить в конфиге BepInEx (`DirectAccess = false`).

## Сборка и установка
```powershell
cd D:\AGaiani
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build-plugin.ps1 -Deploy
```
Скрипт сам находит `BepInEx.dll` и `UnityEngine.CoreModule.dll` в папке игры, собирает и копирует `AniBridge.dll` в `MOHS2\Mods\[plugs]AniBridge\BepInEx\plugins\`. Один раз в Mod Organizer: F5 и галочка у `[plugs]AniBridge`. Запуск Studio только через Mod Organizer. В журнале BepInEx должна появиться строка `AniBridge 0.1.0 слушает 127.0.0.1:37201`.

## Проверка без игры
`python -m tools.bridge.mock_server` поднимает поддельную Studio с тем же протоколом.
