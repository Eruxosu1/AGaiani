# План и очередь работ

Обновляйте чекбоксы по мере выполнения (и добавляйте строку в `CHANGELOG.md`).

## Курс: автономия (решение 2026-12-03, `docs/09_AUTONOMY.md`)
Человек не настраивает Studio и не снимает клипы: программа сама управляет параметрами Ани, сама снимает и оценивает кадры, управляет ей нейросеть. Старая ручная инструкция `docs/08_NEXT_STEPS.md` остаётся запасным путём.

## Следующие шаги (начните отсюда)
0. Проверка цепочки до калибровки (можно параллельно): `python tools\clip\compose_short.py promo.mp4 --clip wave --pos bl --width 600 --start 1.5 --fade 0.4 --out renders\first_short.mp4`, прислать кадр результата.

1. Закрыть Studio, накатить патч, собрать плагин (0.6.0): `powershell -NoProfile -ExecutionPolicy Bypass -File scripts\build-plugin.ps1 -Deploy`; запустить Studio через Mod Organizer, загрузить Main.
2. `python -m tools.brain.autoframe --save`: программа сама подберёт рамку кадра, чтобы жесты не обрезались (`character/camera.json`).
3. Проверка одного жеста: `python -m tools.brain.shoot --name greet --wrap-idle 0.6`, затем `python -m tools.clip.clip_qa renders\frames\greet` (перескоки и обрезка) и `python -m tools.clip.contact_sheet renders\frames\greet --every 5 --out renders\greet_sheet.png`.
4. Если хорошо: `python -m tools.brain.library` (пересъёмка всей библиотеки, около 20 минут).
4. Калибровка эмоций (D4): `python -m tools.brain.calibrate status` покажет шаг: capture parts (Studio открыта) -> judge parts (Studio закрыта, Ollama запущена) -> capture combos -> judge combos; результат: `character/emotions.json` и лист `renders/calibration/emotions_sheet.jpg`.
5. Дальше всё делает программа: образ Ани (D5), шорт из события (D6).

## Этап A: визуал и библиотека клипов (без кода)
- [x] Собрать MOHS2 и просканировать (`tools/mohs2/scan_mohs2.py`)
- [x] Пробный персонаж Main
- [x] Прозрачный рендер через Screenshot Manager (Composite): работает
- [x] VideoExport установлен вручную и записал 5 с (60 к/с, 300 кадров, около 2 мин)
- [x] Аудит карточки Main: только ассеты игры
- [x] Кадры с альфой из VideoExport: PNG RGBA лежат в `MO\overwrite\UserData\VideoExport\Frames\<дата>\`
- [x] Собрать WebM из реальных кадров (`frames_to_alpha.py`): получилось, превью на зелёном чистое
- [ ] Подобрать сглаживание краёв волос (upsampling, `--feather`, шейдер волос)
- [ ] Отдельный профиль Mod Organizer `AniSFW` (только нужные плагины)
- [ ] Финальный дизайн Ани: образ, цвета, фирменная деталь ANIMAGROSS; лист персонажа и эмоций
- [ ] Библиотека клипов по `docs/07_CLIP_LIBRARY.md`: idle, talk_a, talk_b, happy, surprised, think, wave, point (сборка: `tools/clip/build_clip.py`)
- [ ] Проверка лицензий и условий (`docs/05_LICENSES_AND_SAFETY.md`)

## Этап B: первые шорты
- [x] Инструмент наложения клипа Ани на ролик: `tools/clip/compose_short.py` (проверен на тестовом видео, альфа сохраняется)
- [ ] Проверить наложение на настоящем промо-ролике с реальным клипом (после съёмки `idle`)
- [ ] Голос: выбрать TTS (русский), тест качества
- [ ] Субтитры, музыка, вертикальный формат 1080x1920
- [ ] 3 пробных шорта на ручное одобрение

## Этап C: раздача через tgKAI
- [ ] Платформы `youtube`, `tiktok`, типы постов `vt_short`, `vt_stream_announce` (`docs/06_TGKAI_INTEGRATION.md`)
- [ ] Публикация только черновиком/приватно с ручным одобрением
- [ ] UTM-метки и статистика переходов на сайт
- [ ] Пометки ИИ-контента на площадках

## Этап D: AniBridge и автономное управление (`docs/09_AUTONOMY.md`)
- [x] Протокол команд, клиент, поддельная Studio, проверка аргументов (`tools/bridge/`, тесты)
- [x] Рот по громкости: WAV -> кривая 0..1 (`tools/brain/lipsync.py`)
- [x] Director (LLM -> проверенный сценарий) и Executor (сценарий -> команды) (`tools/brain/`), проверено на mock
- [x] Код плагина 0.1: TCP на 127.0.0.1, `ping`, `introspect`, `list_chars`, `get_member`, `set_member`, `invoke` (**не собирался**)
- [x] D1: плагин собран, `ping` и `list_chars` отвечают из Studio (Unity 2018.4.11)
- [x] D2: `probe_api.py` на живой Studio, отчёт получен; команды лица, рта, взгляда, моргания, анимации, камеры и кадра написаны в плагине 0.2 (проверка: `tools/bridge/selftest.py`)
- [x] D3a: `render_frame` через Screenshot Manager, прозрачность (composite) подтверждена на живой Studio
- [x] D3b: первый клип `idle` снят программой без ручной работы (серия кадров, сборка, проверка шва)
- [x] D3c: библиотека клипов одной командой `python -m tools.brain.library`: 10 клипов сняты (idle, talk_a, talk_b, think, wave, surprised, nod, shake, shy, greet, clap); `happy` ждёт калибровки эмоций, `point` не найден в каталоге
- [ ] D3d: качество клипов: плавные переходы между анимациями (pose_snapshot/pose_blend в плагине 0.6.0), автоподбор рамки кадра без обрезки (`tools/brain/autoframe.py`), автопроверка (`tools/clip/clip_qa.py`: перескоки и обрезка); пересъёмка библиотеки
- [ ] D4 (порядок после v6): `calibrate critic` (проверка Ollama), `capture parts --redo` (Studio; даёт листы `parts_sheet_*.jpg`), `judge parts`, `capture combos --redo`, `judge combos`; если критик слаб, эмоции выбираются по листам: `calibrate set` и `verify`. Предыдущая запись: калибровка эмоций лица критиком (VLM): прошла на живой Studio, результат слабый из-за незамороженной анимации и чёлки на бровях; исправлено (v2), нужен повтор: `calibrate reset`, затем 4 шага; клипы `happy`, `talk_happy`, `sad`, `angry` снимаются `library` после повтора. Эмоции на бровях потребуют причёски с видимыми бровями (D5)
- [ ] D4b: калибровка взгляда (`character/look.json`) и краёв волос тем же способом
- [ ] D5: образ Ани параметрами (рабочий вариант B), аудит `audit_card.py`
- [ ] D6: шорт из одного текстового события (Director -> Executor -> съёмка -> `compose_short.py`)
- [ ] Выбор LLM и VLM (локально через Ollama или внешний API), проверка Director на реальной модели

## Этап E: живой эфир
- [ ] OBS: захват окна Studio с хромакеем или прозрачностью
- [ ] Связка с ag-vtuber из ТЗ (реплики, эмоции, события)
- [ ] Резервная задержка эфира и кнопка остановки (по ТЗ)

## Этап F: сайтовая часть из ТЗ
- [ ] `/vtuber`, аккаунт `is_ai`, шина событий, каталог действий: по исходному ТЗ, отдельным проектом animagross
