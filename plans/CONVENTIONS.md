# Как устроен код и чего нельзя ломать

Краткая выжимка для агента. Подробности — в `README.md` проекта (раздел «Устройство») и в docstring'ах модулей. Внешний вид страниц — **`DESIGN.md`** в корне (классы, цвета, рецепты страниц); новую страницу собирают по нему.

## Стек и окружение
- Django 5.2, PostgreSQL 16, Docker Compose (`db` + `web`, порт `127.0.0.1:8000`), uv, ruff, pytest-django.
- HTMX + Alpine + Tailwind v4. CSS собирается `npm run build` из `static/src/input.css` в `static/css/app.css` (собранный файл коммитится: на сервере нет Node).
- Иконки — Tabler, **локально**: `npm run vendor` копирует нужные SVG в `static/icons/`, в шаблоне `{% load ui %}{% icon "name" "size-4" %}`. Новую иконку добавить в список в `scripts/copy-vendor.mjs`.
- i18n: ru и en. Строки — `gettext`/`gettext_lazy`/`{% translate %}`; русский перевод вписывать руками в `locale/ru/LC_MESSAGES/django.po` (без fuzzy), потом `compilemessages` в Docker.
  Строки собирать без тестов: `docker compose exec -T web uv run python manage.py makemessages -l ru --ignore=tests/* --ignore=.venv/* --ignore=node_modules/*`.
  **Кодировка:** файлы с кириллицей (`.po`, шаблоны, планы) писать только в UTF-8 — инструментом правки файлов или `python` (`open(path, "w", encoding="utf-8", newline="
")`). **Никогда** через PowerShell 5.1 `Set-Content`/`Out-File`/`>` — кириллица превращается в `???`. После правки `.po` проверить, что нет `msgstr` из одних `?` (тест `tests/test_translations.py`), и посмотреть страницу под `ru` в браузере.
- Часовой пояс Asia/Tashkent. Деньги — целые суммы в сумах (`apps/core/money.py`: `format_sum`).
- **Только локально**: никаких CDN, внешних API, облачных сервисов, Google Fonts.

## Зависимости между приложениями (не нарушать)
```
core, accounts, realtime  <-  ui  <-  comments  <-  catalog, staff, students  <-  groups  <-  schedule
                                                                      groups  <-  attendance  <-  billing
                                                                      groups  <-  catchups
```
`audit`, `tasks` и `dashboard` стоят над разделами: экран журнала `audit.journal` читает политики всех приложений, `tasks` ссылается на учеников и заявки, `dashboard` собирает главную; сами они никем не импортируются. При этом `audit.models`/`audit.events` — инфраструктура журнала, в которую может писать любой слой (`staff` пишет туда смену пароля).
- **Меню приложения** — одно, слева (`templates/components/app_nav.html`, на телефоне — за кнопкой «Меню»). Приложение добавляет пункты в `AppConfig.ready()` через `ui.navigation.register_header_link(HeaderLink(...))`: `group` (`HOME`, `STUDY`, `PEOPLE`, `MONEY`, `ADMIN`), `roles` экрана, у подстраниц — `nav_key`. Текущий пункт отмечается по `section_key` + `nav_key` экрана. Боковых меню у разделов нет; несколько списков одного пункта — вкладки `section_tabs` (как у справочников).
- **Быстрый поиск (Ctrl+K)** — `ui.search.register_search_provider(SearchProvider(...))` в `AppConfig.ready()`: `search(user, term, limit)` сужает строки так же, как список раздела (преподаватель — только своё, телефоны и номера договоров — только тем, кто их видит), один-два запроса на поставщика.
- **Главная страница** (`apps/dashboard`) собирается из того, что регистрируют приложения через `ui.home`: `register_home_stat(HomeStat(...))` — число со ссылкой, `register_home_panel(HomePanel(...))` — блок со своим шаблоном; у каждого `roles`. Главная не импортирует разделы.
- Нижний слой не импортирует верхний. `students` не знает про `groups`: связь — через точки расширения, которые `groups` заполняет в `AppConfig.ready()` (`students.policy.register_teacher_student_scope`, `ui.card_regions.register_card_region`, `ui.navigation.register_header_link`).
- `apps/schedule` — только представление; его никто не импортирует.
- Новые шаги: посещаемость/деньги/договоры зависят от `groups`, но `groups` не должен зависеть от них. Нужен блок на карточке группы или ученика — через `register_card_region`.

## Модели
- Все записи — наследники `AuditedModel` (`apps/core/models.py`): метки времени, история (simple_history), **архив вместо удаления** (`delete()` бросает ошибку; `archive(by=)`, `restore(by=)`), `save_as(user, reason=)`.
- Менеджеры: `objects` — без архивных, `all_objects` — все.
- Внешние ключи — `on_delete=PROTECT`.
- Уникальность «среди неархивных» — `unique_among_not_archived`.
- Проверки инвариантов: `clean()`, при восстановлении — хук `validate_restore()`.

## Сервисы и блокировки
- Изменения, затрагивающие несколько записей или общие ресурсы, идут через `apps/<app>/services.py`: всё в `transaction.atomic`, нужные строки берутся `select_for_update()` **в одном порядке**:
  `enrollment → student → contract → group → lesson → attendance → catchup → discount → charge → payment → booking → room → teacher → application → task → expense`
  (занятия и отметки — шаг 6, `apps/attendance/services.py`; скидки, начисления и оплаты — шаг 7,
  `apps/billing/services.py`; договоры — шаг 8, `apps/contracts/services.py`: ученик, затем договор;
  заявки — шаг 9, `apps/waitlist/services.py`: заявка блокируется последней, после зачисления,
  студента и договора, которые она затрагивает;
  отработки — шаг 10, `apps/catchups/services.py`: ученик, затем пропущенные отметки, затем отработка, кабинет и саппорт).
  Набор строк одного типа — по `pk`, весь набор до следующего типа.
  Флаги оплачиваемых занятий (`is_billable`) читаются после блокировки группы: их меняют только под ней.
  Новые сущности встраивать в этот порядок и описывать в docstring сервиса.
- Отказы — `ValidationError` с ключом по имени поля модели; `WriteFormView` сам покажет их у полей формы.
- Админка Django ходит через те же сервисы (`AuditedModelAdmin` с хуками `_archive_one`/`_restore_one`); записи, которые меняются только сервисами, в админке — только просмотр.

## Права
- Роли: ADMIN, MANAGER, TEACHER, SUPPORTER (`apps/accounts/roles.py`).
- На экранах: класс-секция с `SectionAccessMixin` + `ScreenMixin`: `read_roles`, `write_roles`, `restore_roles` (по умолчанию ADMIN), `scope_queryset` (сужение видимого). Проверки ролей — в Python-хелперах `policy.py`, **не** в шаблонах.
- Преподаватель видит только свои группы и их учеников (`groups.policy.visible_groups`, `students.policy.visible_students`), **не видит телефонов, денег, номеров договоров**. Скрытые поля истории — `history_withheld_fields`.
- Цены и деньги (начисления, скидки, оплаты, баланс, должники) видят только админ и менеджер: одно правило `accounts.roles.MONEY_ROLES` / `can_handle_money`, через него `groups.policy.can_see_price` и `billing.policy.can_see_money`; регионы денег для остальных не строятся, поля — в `billing.policy.history_withheld_fields`.

## Экраны (общий слой `apps/ui`)
- Списки: `ArchivableListView` / `FilteredListView` + `Column`, `ListFilter`, `RowAction` (`apps/ui/listing.py`), шаблон `ui/list.html`.
- Карточки: `ArchivableDetailView` (`ui/detail.html`): сведения, регионы, комментарии, история.
- Формы: `WriteCreateView` / `WriteUpdateView` (`ui/form.html`), `StyledFormMixin`, `InlineFormsetMixin`; поля `SumField` (сумма «690 000») и `MonthField` (`YYYY-MM`) — в `apps/ui/forms.py`; годы CRM и `shift_month` — `apps/core/months.py`.
- Архив/восстановление: `ArchiveView` / `RestoreView` (хуки `archive_record` / `restore_record`).
- URL'ы набора экранов: `archivable_urls(route, list_view=..., form_class=..., section=..., ...)`.
- Комментарии: `CommentFeedMixin` + `comment_urls`. История: `history_entries`.

## Интерфейс
- Дизайн (ветка `ui-refresh`): таблицы и сетка — «как Google Таблицы» (`.sheet`, `.sheet-frame`), остальное — SaaS: `.card card-padded`, `.btn`, `.btn-primary`, `.btn-danger`, `.input`, `.badge`, `.badge-alert`, `.avatar`, `.seat-bar`, `.nav-link`, `.tab`. Цвета — только токены темы из `static/src/input.css` (никаких `bg-amber-50` в шаблонах).
- Перед новым экраном: скилл `ui-consistency:finding-patterns` (чек-лист), потом строить из общих компонентов (`components/page_header.html`, `empty_state.html`, `messages.html`, `form_field.html`, `avatar.html`, `seat_bar.html`, `nav_item.html`).
- Формы с секциями используют `max-w-3xl`, короткие формы по умолчанию — `max-w-xl`. Сетка расписания плотнее списков.
- Иконкам — `aria-hidden`, кнопкам из одной иконки — `aria-label`. Контраст текста — не ниже WCAG AA.
- Тихая кнопка внутри шапки листа (меню «⋯» столбца) — `btn btn-sm btn-icon btn-ghost`; `.btn-ghost` — общий класс в `static/src/input.css`, свой «прозрачный» стиль в шаблоне не писать.
- Всплывающее меню — компонент Alpine `popupMenu()` из `static/js/menu.js` (подключён в `base.html`). Разметка называет только части:
  `<div x-data="popupMenu()" x-bind="root">`, кнопка `id="…-trigger" x-ref="trigger" x-bind="trigger"` с `aria-label`,
  меню `id="…-menu" x-ref="menu" x-bind="menu" x-cloak role="menu" aria-labelledby="…-trigger" class="menu"`, пункты `role="menuitem…"` с `tabindex="-1"` и классом `.menu-item`.
  Клавиатура, `aria-expanded`/`aria-controls`, положение (`fixed`, не обрезается прокруткой листа) — в компоненте, не в шаблоне.

## HTMX: контракт ответов
- Отказ по правилу (сервис бросил `ValidationError`, неверное значение из списка) → **200** с перерисованным фрагментом и сообщением `role="alert"` внутри него (как лента комментариев и ячейка посещаемости).
- Испорченный запрос (нечисловой id и т. п.) → **400** с заголовком `HX-Reswap: none`: на странице ничего не меняется.
- Чужая запись → 404, нет права → 403, как у обычных страниц.
- Глобальной подмены ответов 4xx (`htmx-config` `responseHandling`) нет и не добавлять.
- CSRF-заголовок один раз на `<body hx-headers=...>` в `base.html`, не на каждой кнопке.

## Тесты
- `tests/test_*.py`, pytest-django, Postgres в Docker. Фикстуры `make_user`, примеры мира — `tests/test_groups.py` (`world`, `make_group`).
- На каждое правило — тест; на права — тесты по каждой роли; на страницы со списками — тест, что число запросов не растёт.
- Теги находок ревью в именах/комментариях тестов: `S<шаг>-OOD-NN`, `S<шаг>-CA-NN`, `S<шаг>-API-NN`.

## Git
- Ветка на задачу; коммиты в свою ветку можно. В `main` — только ревьюер после согласия пользователя.
- Не коммитить: `.enola/`, `.claude/`, секреты, `.env`.
- Окончания строк: в рабочем дереве LF, предупреждения git про CRLF — нормально.

## Всплывающее окно для коротких форм (задача 25)
- Ссылка на форму с атрибутом `data-modal` открывает её в `<dialog id="modal">` (`static/js/modal.js`, `apps/ui/modal.py`). Страница формы должна строиться на `ui/form.html`: в окне она рисуется без меню (`ui/modal_frame.html`), отправляется htmx в окно, а успешный редирект превращается в `HX-Redirect`. Для строки таблицы — `RowAction(modal=True)`.
- В окно — только короткие формы (несколько полей). Длинные формы (ученик, группа, договор со сканом) открываются страницей.
