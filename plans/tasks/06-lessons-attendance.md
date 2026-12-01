# Задача 06 — Занятия и посещаемость

## Цель
Добавить учёт занятий группы (`Lesson`) и отметку посещаемости (`Attendance`): автоматическое открытие месяца на 12 оплачиваемых занятий по расписанию группы, отмена и перенос отдельных занятий, быстрая таблица посещаемости «ученики × занятия» (в стиле Google Таблиц, с HTMX) и блоки посещаемости на карточках группы и ученика.

## Разделы SPEC
- `SPEC.md §5.6` — Занятия и посещаемость
- `SPEC.md §5.4.1` — Работа менеджера с группой (открытие месяца на 12 занятий)
- `SPEC.md §5.8` — Деньги (12 занятий в месяце, даже если по календарю 13)
- `SPEC.md §4` — Роли и права (менеджер/админ — всё; преподаватель — только свои группы, отмечает посещаемость; саппорт — читает)

## Решения и допущения
- **Q-04 (13-е занятие в месяце):** если по дням недели в календарном месяце получается 13 занятий (например, Пн/Ср/Пт в ноябре 2026), `open_month` создаёт занятия на все подходящие даты месяца в рамках `[group.start_date, group.end_date]`, чтобы преподаватель мог отмечать посещаемость в любой фактический учебный день; первые 12 занятий получают `is_billable=True`, а 13-е и последующие — `is_billable=False` (помечено `# ASSUMPTION(Q-04)`).
- Преподаватель отмечает посещаемость только в своих группах (`visible_groups`), но не открывает месяц и не отменяет/переносит занятия — эти действия доступны менеджеру и админу (`SPEC §5.4.1`).
- На отменённом занятии посещаемость не отмечается.
- Зависимости: новое приложение `apps/attendance` зависит от `groups`, `students`, `ui`, `accounts`, `core`. `apps/groups` и `apps/students` не импортируют `apps/attendance` — блоки на их карточках регистрируются в `AttendanceConfig.ready()` через `register_card_region`.

## Модели (`apps/attendance/models.py`)
Все модели наследуют `AuditedModel`, внешние ключи — `on_delete=PROTECT`.

1. **`Lesson`** (`AuditedModel`):
   - `group`: `ForeignKey(Group, on_delete=PROTECT, related_name="lessons")`
   - `date`: `DateField`
   - `start_time`: `TimeField`
   - `duration_minutes`: `PositiveSmallIntegerField`
   - `status`: `LessonStatus` (`planned`, `cancelled`, `rescheduled`)
   - `rescheduled_to_date`: `DateField(null=True, blank=True)`
   - `rescheduled_to_time`: `TimeField(null=True, blank=True)`
   - `billing_month`: `DateField(null=True, blank=True)` (первое число месяца `YYYY-MM-01`)
   - `is_billable`: `BooleanField(default=True)`
   - Уникальность среди неархивных (`unique_among_not_archived`): `(group, date)`.
   - В `clean()`: при `status == rescheduled` обязательна `rescheduled_to_date` (и она должна отличаться от `date` или времени); для `planned`/`cancelled` поля переноса очищаются или запрещены.

2. **`Attendance`** (`AuditedModel`):
   - `lesson`: `ForeignKey(Lesson, on_delete=PROTECT, related_name="attendances")`
   - `enrollment`: `ForeignKey(Enrollment, on_delete=PROTECT, related_name="attendances")`
   - `status`: `AttendanceStatus` (`present` — Был, `absent` — Не был, `excused` — Отпросился)
   - `note`: `CharField(max_length=200, blank=True)`
   - Уникальность среди неархивных (`unique_among_not_archived`): `(lesson, enrollment)`.
   - В `clean()`: `enrollment.group_id == lesson.group_id`.

## Сервисы и блокировки (`apps/attendance/services.py`)
Порядок блокировок `select_for_update()` расширяет порядок из `CONVENTIONS.md`:
`enrollment → student → group → lesson → attendance` (при операциях, не трогающих брони/кабинет).

- `open_month(group, *, year, month, by) -> list[Lesson]`:
  Блокирует `group`. Находит даты в `(year, month)` по `group.weekdays` в границах `[group.start_date, group.end_date]`, пропускает уже существующие (неархивные) занятия на эти даты, создаёт недостающие со статусом `planned`, `billing_month=date(year, month, 1)`. Первые 12 занятий месяца (включая уже созданные) — `is_billable=True`, остальные — `is_billable=False`. Если подходящих дат в месяце нет — `ValidationError`.
- `cancel_lesson(lesson, *, by) -> Lesson`:
  Блокирует `lesson`. Переводит в `cancelled`.
- `reschedule_lesson(lesson, *, to_date, to_time=None, by) -> Lesson`:
  Блокирует `lesson`. Переводит в `rescheduled` с `rescheduled_to_date` и `rescheduled_to_time`.
- `restore_lesson_planned(lesson, *, by) -> Lesson`:
  Блокирует `lesson`. Возвращает в `planned`, очищает поля переноса.
- `mark_attendance(lesson, enrollment, *, status, note="", by) -> Attendance`:
  Блокирует `enrollment → group → lesson → attendance`. Проверяет, что `lesson` не отменён и `enrollment.group_id == lesson.group_id`. Создаёт или обновляет запись `Attendance` через `save_as(by)`.
- `clear_attendance(lesson, enrollment, *, by) -> bool`:
  Архивирует отметку посещаемости (если нужно снять отметку).

## Экраны и интерфейс
- URL-маршруты (`apps/attendance/urls.py`, пространство имён `attendance`):
  - `groups/<int:pk>/attendance/` — лист посещаемости группы (фильтр по месяцу `YYYY-MM`, кнопка «Открыть месяц» для менеджера/админа, таблица `.sheet` «ученики × занятия» с быстрым переключением статуса по HTMX, действия отмены/переноса занятия для менеджера/админа).
  - `groups/<int:pk>/attendance/open-month/` (POST) — открыть месяц.
  - `groups/<int:pk>/attendance/mark/` (POST, HTMX) — отметить посещаемость в ячейке таблицы.
  - `lessons/<int:pk>/cancel/` (POST) — отменить занятие.
  - `lessons/<int:pk>/reschedule/` (GET/POST) — перенести занятие.
  - `lessons/<int:pk>/restore-planned/` (POST) — вернуть занятие в «По плану».
- Регионы карточек (`register_card_region`):
  - На карточке `Group`: краткая сводка занятий текущего месяца + ссылка на лист посещаемости группы.
  - На карточке `Student`: последние отметки посещаемости ученика по его группам.
- Весь интерфейс — на классах темы (`.sheet`, `.sheet-frame`, `.sheet-sticky-col`, `.card card-padded`, `.btn`, `.badge`), с иконками Tabler и русским переводом в `locale/ru/LC_MESSAGES/django.po`.

## Права (`apps/attendance/policy.py`)
- Чтение посещаемости: `ADMIN`, `MANAGER`, `SUPPORTER` (все группы), `TEACHER` (только свои через `visible_groups`).
- Отметка посещаемости: `ADMIN`, `MANAGER`, `TEACHER` (только свои группы). `SUPPORTER` — только чтение.
- Открытие месяца, отмена и перенос занятий: `ADMIN`, `MANAGER`.

## Тесты (`tests/test_attendance.py`)
- Модели и ограничения: уникальность `(group, date)` и `(lesson, enrollment)` среди неархивных, проверка `enrollment.group == lesson.group`, валидация переноса.
- Генерация месяца (`open_month`): 12 занятий, границы `start_date`/`end_date`, повторный вызов идемпотентен, 13-е занятие помечается `is_billable=False`, пустой месяц даёт `ValidationError`.
- Отмена/перенос/восстановление занятия и запрет отметки на отменённом занятии.
- Быстрая отметка посещаемости (включая HTMX-ответ), обновление статуса, история изменений.
- Права по всем 4 ролям (`admin`, `manager`, `teacher` свой/чужой, `supporter`), аноним.
- Регионы карточек группы и ученика, отсутствие лишних SQL-запросов на листе посещаемости.

## Определение готовности
- Выполнены все пункты выше.
- Переводы добавлены в `locale/ru/LC_MESSAGES/django.po` и скомпилированы.
- Прошли проверки: `ruff check .`, `ruff format --check .`, `makemigrations --check --dry-run`, `compilemessages`, `pytest -q`.
- Обновлены `plans/STATUS.md` (`на проверке`) и `plans/HANDOFF.md`.
