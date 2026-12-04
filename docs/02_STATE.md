# Текущее состояние (на 2026-12-03)

Здесь только то, что проверено; непроверенное помечено. Обновляйте этот файл после каждого шага.

## Окружение
- ПК на Windows, видеокарта RTX 2060 Super (8 ГБ). Visual Studio Code установлен.
- .NET SDK 10.0.404 установлен (проверено 2026-11-26).
- Игровая сборка: `E:\uTorria\Downloads\MOHS2` (около 177 ГБ, ~20 тыс. файлов). Это Honey Select 2 под управлением Mod Organizer.
  - `Data\`: `HoneySelect2.exe`, `HoneySelect2VR.exe`, **`StudioNEOV2.exe`** (Studio, редактор сцен), `InitSetting.exe`.
  - `Mods\`: около 6300 `.zipmod` и сотни BepInEx-плагинов (папки вида `Mods\[plugs]Имя\BepInEx\...`).
  - `MO\`: Mod Organizer, профили `Game` и `HS2Plug`. **Новые файлы игры попадают в `MO\overwrite\`.**
  - `_resources\`: архивы (VideoExport, VNGE, MeshExporter, CharacterExport и др.), справка.
- Запускать Studio нужно **через Mod Organizer** (иначе виртуальные папки модов не подхватятся).
- Результат сканирования лежит в папке `MOHS2_scan` (summary.md, tree.txt, files.csv, zipmods.csv); создаётся `tools/mohs2/scan_mohs2.py`.

## Что есть в сборке полезного (по результатам сканирования)
- Анимация и позы: Timeline, HS2PE, FKIK, AdvIKPlugin, KineMod, PoseLoader, AnimationController, мокап-анимации K1T0-K1TN.
- Взгляд и мимика: EyeControl, EyeLookAdjuster; в архивах AdditionalExpression.
- Съёмка: Screenshot Manager (BepisPlugins, v21.1.2.1), VideoExport v1.8.
- Для разработки плагинов: HS2API (с документацией), RuntimeUnityEditor (C#-консоль в игре), dnSpy, SB3Utility (FBX).
- **Нет плагина внешнего управления** (ни VMC, ни OSC, ни WebSocket): `AniBridge` придётся писать самим.

## Персонаж Main (пробный)
- Карточка: `MO\overwrite\UserData\chara\female\HS2ChaF_20261125100901243_Main.png`.
- Аудит (`audit_card.py`): блок Sideloader есть, но **список модовых ресурсов пуст: персонаж собран из ассетов игры**. В карточке есть данные плагинов MoreAccessories и `com.fairbair.hs2_boobsettings` (настройки, не ассеты).
- Образ нейтральный (тёмные волосы, чёлка, чёрный топ, шорты): это тест, не финальная Ани.

## Прозрачный рендер
- Studio -> окно «Screenshot settings» (Shift+F11): **Transparent background = Composite**, размер 1080x1920, рендер клавишей F11.
- Проверено на файле рендера: RGBA 1080x1920, 57% пикселей полностью прозрачны, 41.6% непрозрачны, 1.4% полупрозрачны. Подложки нет.
- Условие из описания плагина: за персонажем не должно быть 3D-объектов (карты); работает в Studio.
- **Проблема:** края волос «дробные» (прядь собрана из точек), в движении может мерцать. `--feather 0.8` в `frames_to_alpha.py` смягчает края (проверено на одном кадре). Другие способы: больший upsampling, шейдер волос. Не решено.

## VideoExport v1.8
- Установлен вручную (распаковка в `Mods\[plugs]VideoExport\`, установщик Mod Organizer архив не принял).
- Окно открывается по Ctrl+E. Рабочие настройки теста: Screenshot Tool = Screenshot Manager, 60 к/с, Limit By = Seconds, 5 с = 300 кадров.
- Скорость: 300 кадров заняли около 2 минут (~0.4 с на кадр при 1080x1920).
- Итоговые `.mp4` лежат в `E:\uTorria\Downloads\MOHS2\Output\`. Фон в mp4 чёрный (в H.264 альфы нет). Галка **Auto Delete Images** по умолчанию удаляет кадры после сборки видео; с выключенной галкой кадры остаются.
- **Кадры лежат в** `MOHS2\MO\overwrite\UserData\VideoExport\Frames\<дата-время>\` (например, `2026-11-26T09-50-44\`). Проверено 2026-11-26.
- Формат кадров: **PNG RGBA 1080x1920 с настоящей прозрачностью** (на проверенных кадрах 54.7% прозрачных пикселей, 1.9% полупрозрачных), около 1.78 МБ каждый. Имена `0.png ... 299.png` без ведущих нулей: порядок нужно считать по числам (`frames_to_alpha.py` это делает).
- Объём: 5 секунд при 60 к/с = 300 кадров, около 530 МБ. Клип 15 с при 30 к/с даст ~800 МБ кадров: после сборки видео кадры удаляйте.
- `renders\test1.webm` собран из реальных кадров, превью на зелёном чистое. Проводник Windows показывает прозрачный WebM с чёрным фоном (нормально): для проверки есть `tools/clip/alpha_viewer.html`.
- Силуэт на реальных кадрах чистый, края волос аккуратные (проверено по одному кадру на зелёном фоне).

## Автономное управление (код 2026-12-03)
- Плагин 0.1 собран и работает в Studio: `ping` (Unity 2018.4.11) и `list_chars` (Main = `OCICharFemale`, ключ 0). Отчёт `probe_api` получен, имена методов лица, рта, взгляда, анимации, камеры и кадра подтверждены (`docs/09_AUTONOMY.md`).
- Первый `selftest` на живой Studio (2026-12-04): работают `get_state`, `set_mouth_open`, `set_expression` (брови, глаза, рот приняты и прочитаны обратно), `set_blink`; шаблонов глаз 16. **Не работают:** `camera` (у реального объекта нет членов `TargetPos` и др.: имена надо узнать через `introspect_path studio:cameraCtrl`) и `render_frame` (`Capture(абс. путь)` файла не создал; вероятно, сохраняет в свою папку, а Mod Organizer перенаправляет в overwrite). Диагностика: `python -m tools.bridge.diag_capture`.
- Диагностика 2026-12-04: у реальной камеры (`Studio.CameraControl`) члены называются `targetPos`, `cameraAngle`, `fieldOfView`, расстояние предположительно в `cameraData.distance`. `GameScreenShot.Capture` и `UnityCapture` вызываются без ошибок, но файл не создают (искали в UserData\cap, overwrite, TEMP, Documents); `modeARGB=False`, `capRate=1`. Выбран обход: `GameScreenShot.CreatePngScreen(w, h, ARGB, cap)` возвращает байты PNG, плагин пишет файл сам.
- Плагин 0.3.0 запущен (selftest 2026-12-04): камера по настоящим именам работает (`targetPos`, `cameraAngle`, `cameraData.distance` как Vector3, `fieldOfView`; сейчас target (0,10,0), angle (15,180,0), distance (0,0,-25), fov 23), кадры 540x960 снимаются через `CreatePngScreen`, рот, лицо и камера меняют кадр. **Но кадры непрозрачные** (`alpha_min=255`, фон тёмно-синий): прозрачность раньше давал Screenshot Manager (Composite), в обход его `CreatePngScreen` альфы не даёт. `mouth_open_max` остаётся 1 при `ChangeMouthOpen(0)`: это предел, а не текущее значение (рот визуально закрывается).
- Диагностика Screenshot Manager (2026-12-04): плагин `Screencap.ScreenshotManager` (HS2_Screencap) найден; настройки: `CaptureAlphaMode=composite`, `ResolutionX/Y=1080/1920`, `DownscalingRate=2`. Есть `DoCaptureRender(w, h, downscaling, AlphaMode)` -> RenderTexture и `WriteTex(rt, alpha, путь)` (корутина записи). Проба `CreatePngScreen` с `modeARGB=true` по-прежнему непрозрачна (`alpha_min=255`).
- **Прозрачность работает** (selftest 2026-12-04, плагин 0.4.0): кадры 540x960 RGBA, `alpha_min=0`, прозрачных 55.1 %, непрозрачных 43.9 %, края волос мягкие (composite). Кадры различаются при движении рта, лица и камеры. `mouth_open` читается из `oiCharInfo.mouthOpen` (исходное 0).
- Плагин 0.5.0 (**не запускался**): `render_sequence` (серия кадров с фиксированным шагом времени: `Time.captureFramerate`, на шаг `timeScale=1`, на съёмку `timeScale=0`), `list_anims` (каталог анимаций из `Studio.Info.dicAnimeLoadInfo`, имя словаря предположительное). Риск: если запись кадра у Screenshot Manager зависит от игрового времени, при `timeScale=0` она не завершится, и плагин вернёт ошибку (таймаут 20 с реального времени).
- Автосъёмка: `python -m tools.brain.shoot --name idle --seconds 3 --loop`; проверено только на поддельной Studio, включая сборку клипа.
- Плагин 0.4.0: `render_frame` вызывает `FirePreCapture`, `DoCaptureRender`, `FirePostCapture`, `WriteTex` у Screenshot Manager (как F11, но с нашим путём и размером); `engine=builtin` оставлен запасным. **Не запускался.** Проверка: `python -m tools.bridge.selftest` (в конце отчёта `transparent_pct` должен быть больше 0).
- Плагин 0.3.1: `find_types`, пути `plugin:<Тип>|...` и `static:<Тип>|...` для доступа к Screenshot Manager; `get_state.mouth_open` из `oiCharInfo.mouthOpen`. **Не запускался.** Следующий шаг: `python -m tools.bridge.diag_screencap`. Какой шаблон лица или взгляда что означает, пока неизвестно (калибровка D4); `character/look.json` и `emotions.json` пусты.
- Съёмка кадра идёт через `GameScreenShot.Capture`: будет ли прозрачность и какой размер, покажет `selftest`.
- Python-часть (`tools/bridge`, `tools/brain`) проверена тестами на поддельной Studio: 31 тест проходит.
- Плагин `aibridge` 0.1 **написан, но не собирался и не запускался**; имена методов игры для лица и рта пока предположения до отчёта `probe_api.py`.
- `character/emotions.json` пуст (null): эмоции не откалиброваны.
- Director проверен только с подставной моделью; реальная LLM не выбрана.

## Модели Ollama (на ПК, `ollama list` 2026-12-03)
- `qwen2.5:7b` (4.7 ГБ) и `qwen2.5:3b`: для Director; `qwen2.5vl:7b` (6.0 ГБ): для Critic; есть ещё `capri-cpu` и `capri-vl-cpu` (другой проект).
- Видеокарта 8 ГБ: `qwen2.5vl:7b` и рендер Studio одновременно не помещаются; работают по очереди.

## Не выяснено
- Как устроена мимика в HS2: шаблоны глаз, бровей, рта плюс параметр открытия рта или морфы (проверять в RuntimeUnityEditor и dnSpy).
- Влияет ли режим Dynamic Bones «Every Frame» на детерминированность волос в VideoExport.
- Нагрузка Studio с Graphics-модами на 2060 Super при рендере (нужен лёгкий профиль AniSFW).

## Журнал решений
- 2026-11-25 D1: Studio как рендерер, экспорт в VRM отложен.
- 2026-11-25 D2: сначала библиотека клипов без кода, потом `AniBridge`.
- 2026-11-25 D3: персонаж оригинальный, взрослый, SFW; Main только пробный.
- 2026-11-25 D4: проект в `D:\AGaiani`, приватный репозиторий GitHub, патчи через `scripts\apply-patch.ps1`.
- 2026-11-25 D5: ничего из игры и модов в git; аудит лицензий до публичной рекламы.
- 2026-12-03 D6: автономия. Человек не настраивает Studio и не снимает клипы; программа сама управляет параметрами, снимает и оценивает кадры, Ани управляется нейросетью (`docs/09_AUTONOMY.md`).
- 2026-12-03 D7: связь с плагином по TCP и строкам JSON (NDJSON) на 127.0.0.1:37201 вместо WebSocket: проще, без внешних библиотек в игре.
- 2026-12-03 D8: плагин работает через отражение (reflection), без ссылки на `Assembly-CSharp`; нейросеть управляет только через проверяемый сценарий, не прямыми вызовами игры.
- 2026-12-03 D9: рабочий образ Ани: B (энергичная стримерша), тёмные волосы как у Main; не финальное решение, меняется параметрами (D5).

## Открытые вопросы
1. **Образ финальной Ани:** рабочий вариант B принят (D9); осталось выбрать фирменную деталь ANIMAGROSS и стиль (маскот сайта или реалистичные 3D-фигурки).
2. Условия использования ассетов Illusion и (если появятся) модов в рекламе: проверить до публичного запуска.
3. Выбор TTS-голоса (русский, лицензия на коммерческое использование). LLM и VLM решено: локальная Ollama (`qwen2.5:7b`, `qwen2.5vl:7b`), качество проверить.
4. Что делать с шейдером и краями волос.
