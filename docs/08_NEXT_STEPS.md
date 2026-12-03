# Полная инструкция: что делать дальше

> **Ручной запасной путь.** Основной курс с 2026-12-03: программа снимает и настраивает всё сама (`docs/09_AUTONOMY.md`, `docs/01_PLAN.md`). Шаги 2-5 ниже нужны, только если автоматика не заработает.

Актуально на 2026-11-26. Выполняйте по порядку; в конце каждого шага указано, что должно получиться. Если что-то не сходится, пришлите нейросети текст ошибки и файл `docs/02_STATE.md` (см. `GITHUB_WORKFLOW.md`, раздел 6).

Уже сделано: сборка MOHS2 просканирована, пробный персонаж Main аудирован (только ассеты игры), прозрачные кадры из VideoExport получены и собраны в WebM с прозрачностью, .NET SDK 10.0.404 установлен.

## Шаг 0. Проверить состояние репозитория
```powershell
cd D:\AGaiani
git status
git log --oneline -6
Test-Path tools\clip\build_clip.py
Test-Path docs\07_CLIP_LIBRARY.md
```
Если обе проверки `Test-Path` дали `True`, все патчи накатаны. Если `False`, накатите по порядку (положив файл в `D:\AGaiani`): сначала `fix-frames-order.patch`, потом `clip-library.patch`:
```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\apply-patch.ps1 -Patch fix-frames-order.patch -Message "frames_to_alpha: natural frame order"
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\apply-patch.ps1 -Patch clip-library.patch -Message "clip library: build_clip, alpha viewer, spec"
```
Проверка инструментов (один раз): `pip install -r requirements.txt`, затем `python -m pytest -q tests`. Ожидается `10 passed` (тест с ffmpeg пропускается, если ffmpeg не найден).

## Шаг 1. Решить образ финальной Ани
Нужно ваше решение (его ждёт нейросеть и вы сами):
- роль: **A** куратор галереи, **B** энергичная стримерша (рекомендуется для шортов), **C** мастер мастерской;
- цвет волос: оставить тёмный, как у Main, или поменять;
- фирменная деталь ANIMAGROSS: значок AG, наушники, нашивка и т.п.
Лицо и пропорции взрослые, одежда обычная, только из ассетов игры (так проще с лицензией). Решение запишите в `docs/02_STATE.md` (раздел «Открытые вопросы»).

## Шаг 2. Сделать карточку Ани
1. Запустите игру `HoneySelect2` через Mod Organizer и откройте режим создания персонажа (в Studio персонажей не редактируют). Возьмите Main как основу, поменяйте причёску, цвет, одежду по выбранному образу, сохраните как `Ani`.
2. Карточка появится в `E:\uTorria\Downloads\MOHS2\MO\overwrite\UserData\chara\female\`.
3. Проверка зависимостей (путь к `zipmods.csv` подставьте свой, он в папке `MOHS2_scan`):
   ```powershell
   python tools\mohs2\audit_card.py "E:\uTorria\Downloads\MOHS2\MO\overwrite\UserData\chara\female\<файл_Ani>.png" "<путь>\MOHS2_scan\zipmods.csv" --out renders\ani_deps
   ```
   Хороший результат: «список ресурсов пуст: персонаж собран из ассетов самой игры». Если показаны моды и авторы, нужно проверить их условия (`docs/05_LICENSES_AND_SAFETY.md`) или заменить предметы.
4. Скопируйте карточку в `D:\AGaiani\character\Ani\`.

## Шаг 3. Подготовить Studio
1. Желательно сделать профиль Mod Organizer `AniSFW` (раздел 7 в `docs/03_RUNBOOK_STUDIO.md`): так меньше нагрузка и нет откровенных модов в сцене.
2. Запустите `StudioNEOV2` через Mod Organizer, загрузите Ani.
3. Уберите карту (кнопка `MAP`): за персонажем не должно быть 3D-объектов.
4. Shift+F11, окно «Screenshot settings»: размер **1080×1920**, «Transparent background» = **Composite**.
5. Поставьте камеру по пояс, вертикально. Камеру и свет больше **не менять** между клипами.
6. Сохраните сцену (кнопка `system`) как `ani_idle`.

## Шаг 4. Снять первый клип `idle`
1. Выделите Ani в Workspace, кнопка `anim`, выберите **нейтральную** анимацию стоя (дыхание, лёгкое покачивание). Откровенные анимации не использовать.
2. Ctrl+E (VideoExport): Screenshot Tool = Screenshot Manager, Framerate **30**, Limit By = Animation (или Seconds = 4), «Auto Delete Images» **выключена**, Start Recording.
3. Скорость около 0.4 с на кадр (4 секунды = 120 кадров, примерно минута).
4. Кадры лягут в `MOHS2\MO\overwrite\UserData\VideoExport\Frames\<дата-время>\` (`0.png`, `1.png`, ...).
5. Соберите клип:
   ```powershell
   python tools\clip\build_clip.py "E:\uTorria\Downloads\MOHS2\MO\overwrite\UserData\VideoExport\Frames\<дата-время>" --name idle --fps 30 --loop --emotion neutral
   ```
6. Прочитайте строку «Шов цикла»: около 1 хорошо; меньше 0.3 значит, что последний кадр дублирует первый (уберите его: `--trim 0 N-2`); больше 1.5 значит, что поза в конце не совпадает с началом (обрежьте по точке повтора).
7. Посмотрите результат `renders\library\ani_main\idle\clip.webm` в `tools\clip\alpha_viewer.html` (Chrome или Edge), меняя цвет фона.
8. Удалите папку с кадрами: 120 кадров занимают около 200 МБ.

## Шаг 5. Снять остальные клипы
Те же шаги 3-4 для каждого клипа из `docs/07_CLIP_LIBRARY.md`: `talk_a`, `talk_b`, `happy`, `surprised`, `think`, `wave`, `point`. Каждый клип начинается и заканчивается в позе `idle`. Имена и эмоции:
```powershell
python tools\clip\build_clip.py "<кадры>" --name talk_a   --fps 30 --loop --emotion neutral
python tools\clip\build_clip.py "<кадры>" --name happy    --fps 30        --emotion happy
python tools\clip\build_clip.py "<кадры>" --name wave     --fps 30        --emotion happy
```
Для остальных клипов (`talk_b`, `surprised`, `think`, `point`) меняются только `--name` и `--emotion`; циклическими (`--loop`) делайте `talk_a`, `talk_b`, `think`.

## Шаг 6. Первый эксперимент со склейкой (наложение Ани на видео)
Прозрачный WebM нужно читать явным декодером `libvpx-vp9` **перед** входным файлом, иначе ffmpeg теряет прозрачность и вместо неё будет чёрный фон:
```powershell
ffmpeg -y -i "<промо_ролик>.mp4" -stream_loop -1 -c:v libvpx-vp9 -i renders\library\ani_main\idle\clip.webm `
  -filter_complex "[1:v]scale=540:-1[ani];[0:v][ani]overlay=W-w-40:H-h-40:shortest=1,format=yuv420p" `
  -c:v libx264 -crf 20 renders\first_short.mp4
```
Ани окажется в правом нижнем углу промо-ролика. Размер и положение меняются в `scale=` и `overlay=`.

То же готовым инструментом `tools/clip/compose_short.py` (сам подставляет `libvpx-vp9`, зацикливает клип, сохраняет звук ролика):
```powershell
python tools\clip\compose_short.py "<промо_ролик>.mp4" --clip idle --out renders\first_short.mp4
python tools\clip\compose_short.py "<промо_ролик>.mp4" --clip wave --pos bl --width 600 --start 1.5 --fade 0.4 --out renders\s2.mp4
python tools\clip\compose_short.py "<промо_ролик>.mp4" --clip idle --out x.mp4 --dry-run   # только показать команду ffmpeg
```
Позиции `--pos`: br, bl, bc, tr, tl, c. `--start` и `--fade` задают появление Ани через N секунд и плавность.

## Шаг 7. Сохранить прогресс
- `renders\library\` в git не попадает (большие файлы): скопируйте её на другой диск.
- Обновите `docs/02_STATE.md` (что снято, какие результаты шва, принятый образ) и отметьте чекбоксы в `docs/01_PLAN.md`. Автосинхронизация отправит изменения на GitHub (раз в 10 минут).

## Шаг 8. Дальше
- **Этап B:** TTS-голос, субтитры и музыка, 3 пробных шорта на ручное одобрение.
- **Этап C:** площадки YouTube и TikTok в tgKAI (`docs/06_TGKAI_INTEGRATION.md`).
- **Этап D:** плагин `AniBridge` (SDK уже установлен): исследование мимики в RuntimeUnityEditor, WebSocket-управление, рот под звук.

## Порядок безопасности
- Токены GitHub, показанные в чате с нейросетью, удалите (Settings -> Developer settings -> Personal access tokens). Для новых сессий токен на 7 дней и только на чтение.
- Контент только SFW, персонаж взрослый, ассеты игры и модов в git не попадают.
- Тяжёлые GPU-задачи по одной: во время рендера Studio не запускайте Ollama и Real-ESRGAN.

## Как продолжить без нейросети или с новой
Откройте `GITHUB_WORKFLOW.md`: раздел 6 (шаблон сообщения и токен), раздел 9 (инструкция для нейросети). Прикрепите к новому чату `GITHUB_WORKFLOW.md`, `docs/02_STATE.md`, `docs/01_PLAN.md` и этот файл.
