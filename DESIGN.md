---
name: "CRM учебного центра"
schema: "freedesignmd/v2 (adapted)"
description: "Рабочий интерфейс CRM учебного центра: таблицы как в Google Таблицах для данных, спокойные SaaS-карточки для остального, один синий акцент, плотная шкала, всё локально."
aesthetic: "minimal, data-dense"
industry: "education CRM (internal tool)"
default_mode: "light"
source_of_truth: "static/src/input.css (@theme + @layer components)"
fonts:
  display: "system-ui sans (Tailwind default stack)"
  body: "system-ui sans (Tailwind default stack)"
  mono: "Tailwind default mono stack (for codes only)"
  rule: "No web fonts from CDNs: the CRM runs without internet. A font is added only as a local file in static/."
colors:
  light:
    ink: "#0f172a"            # main text
    ink-soft: "#334155"       # sheet header text, neutral pill text
    muted: "#475569"          # secondary text, menu links
    canvas: "#f5f7fa"         # page background
    surface: "#ffffff"        # cards, sidebar, inputs, menus
    hover: "#f1f5f9"          # hover on white
    canvas-hover: "#e7ecf2"   # hover on canvas (menu, tabs)
    line: "#e2e8f0"           # hairlines, card borders, gridlines
    line-strong: "#cbd5e1"    # control borders
    accent: "#185fa5"         # primary action, links, current menu item, focus
    accent-hover: "#134d87"
    accent-soft: "#e6f0fa"    # current menu item / tab fill, «excused» mark
    danger: "#b91c1c"
    danger-soft: "#fef2f2"
    danger-pill: "#fee2e2"
    danger-ink: "#991b1b"
    success: "#047857"
    success-soft: "#ecfdf5"
    warning: "#92400e"
    warning-soft: "#fffbeb"
    sheet-head: "#f1f5f9"
    sheet-hover: "#eef3f9"
  dark: "not designed yet (see «Тёмная тема» below)"
tints:   # schedule blocks by direction, avatars by name: fill / ink / edge
  - ["#e0f2fe", "#075985", "#38bdf8"]
  - ["#d1fae5", "#065f46", "#34d399"]
  - ["#ede9fe", "#5b21b6", "#a78bfa"]
  - ["#ffe4e6", "#9f1239", "#fb7185"]
  - ["#ccfbf1", "#115e59", "#2dd4bf"]
  - ["#e0e7ff", "#3730a3", "#818cf8"]
  - ["#ecfccb", "#3f6212", "#a3e635"]
  - ["#fae8ff", "#86198f", "#e879f9"]
  booking: ["#fef3c7", "#78350f", "#fbbf24"]
  catchup: ["#ffe5d5", "#7c2d12", "#ea580c"]
type:   # Tailwind sizes; the product scale (dense)
  h1: { class: "text-2xl font-semibold", px: 24, use: "one per page: page title or greeting" }
  h2: { class: "text-lg font-semibold", px: 18, use: "card / section title (text-xl on the home page sections)" }
  body: { class: "text-sm", px: 14, use: "everything in sheets, forms, menus" }
  small: { class: "text-xs", px: 12, use: "badges, notes under values, sm buttons" }
  stat: { class: "text-2xl font-semibold tabular-nums", px: 24, use: "home page numbers" }
  numbers: "tabular-nums for sums, counts, dates in columns (.sheet-num aligns right)"
spacing: [4, 6, 8, 12, 16, 20, 24, 28, 32]   # Tailwind 1, 1.5, 2, 3, 4, 5, 6, 7, 8
radius: { control: "8px (rounded-lg)", sm-control: "6px (rounded-md)", card: "12px (rounded-xl)", pill: "9999px" }
shadow: { card: "0 1px 2px rgb(15 23 42/.04), 0 1px 3px rgb(15 23 42/.04)", control: "shadow-xs", menu: "shadow-lg" }
sizes: { control: "h-9 (36px)", control-sm: "h-7 (28px)", sidebar: "w-60 (240px)", content-max: "max-w-7xl (1280px)" }
breakpoints: { sm: 640, md: 768, lg: "1024 — sidebar appears", xl: "1280 — record cards split in two columns" }
motion: "almost none: hover colour changes and `transition` on stat tiles. No entrance animations. Live updates swap content in place (htmx settle:0ms)."
contrast: "Every text/background pair is WCAG AA (4.5:1). One visible focus ring everywhere: 2px accent outline, 2px offset."
---

# DESIGN.md — CRM учебного центра

Этот файл — правила внешнего вида для всех, кто делает страницы CRM (люди и ИИ-агенты). Значения выше взяты из `static/src/input.css`; **если они расходятся — прав `input.css`**, а этот файл надо поправить. Новую страницу сначала собирают из готовых классов и шаблонов ниже; новый класс — только если ни один не подходит, и тогда он добавляется в `input.css` и сюда.

## Характер
- **Рабочий инструмент, а не витрина.** Менеджер проводит здесь весь день: плотно, спокойно, без декора. Данные — главное.
- **Таблицы как в Google Таблицах** (пользователи пришли оттуда): чёткие линии сетки, заголовок столбцов на сером, строка подсвечивается при наведении, цвет блока в расписании — по направлению.
- **Остальное — спокойный SaaS:** белые карточки со скруглением 12px на светло-сером фоне, аватары с инициалами, бейджи-«таблетки», полоска заполненности группы.
- **Один акцент — синий `accent`.** Он означает «главное действие / ссылка / где я сейчас / фокус». Красный — только опасное действие, долг, тревога. Зелёный — «был», успех. Янтарный — «нужно действие».
- **Русский по умолчанию**, английский — второй язык. Все подписи через `{% translate %}` / `gettext`, перевод в `locale/ru/LC_MESSAGES/django.po` (UTF-8, не через PowerShell).

## Каркас страницы
- `templates/base.html`: слева **одно меню** (`components/app_nav.html`) с 1024px, ниже — кнопка «Меню». Внизу меню — пользователь, язык, выход. Шапки над страницей нет.
- Контент: `max-w-7xl`, отступы `px-4 py-6`, с 1024px `lg:px-8`.
- Раздел с несколькими списками одного пункта — **вкладки** над страницей (`section_tabs`, как у справочников), не второе меню.
- В начале страницы — `components/page_header.html`: заголовок `h1` слева, кнопки справа. **Один `h1` на странице.**

## Рецепты страниц
| Страница | Шаблон / класс | Правила |
|---|---|---|
| Список | `ui/list.html` (`FilteredListView` / `ArchivableListView`) | Фильтры формой над таблицей, «Применить» и «Сбросить»; таблица `.card.sheet-frame > table.sheet`; действия строки — `components/row_actions.html`; пусто — `components/empty_state.html` с кнопкой «Добавить» |
| Карточка записи | `ui/detail.html` (`ArchivableDetailView`) | Кнопки «Изменить» / «В архив» в шапке; основная колонка + блоки других приложений (`register_card_region`); две колонки только с 1280px (`xl:grid-cols-2`); внизу комментарии и история |
| Форма | `ui/form.html` | Поля через `components/form_field.html`; ошибка поля под полем (`.field-error`), общая — сверху (`role="alert"`); кнопки: основная `btn-primary` + «Отмена» (`btn`), опасная форма — `submit_style="btn-danger"` |
| Блок на карточке | `section.card.card-padded` с `h2.text-lg.font-semibold` | Короткая таблица внутри — `.sheet-boxed`, кнопки — `btn-sm` |
| Главная | `dashboard/home.html` | Приветствие (`h1`) + дата; плитки `.card.card-padded.stat-tile` (`register_home_stat`); панели (`register_home_panel`) — карточки с `h2` |

## Компоненты (классы из `input.css`)
- **Кнопки:** `.btn` (h-9, белая, рамка `line-strong`), `.btn-primary` (синяя — одна главная на экране/блоке), `.btn-danger` (красный текст), `.btn-sm` (h-7, в таблицах и блоках), `.btn-ghost` (без рамки, в заголовке столбца), `.btn-icon` (только иконка — обязательно `aria-label`).
- **Поля:** `.input` (h-9; `textarea.input` выше), `.input-sm`, подпись `.field-label`, ошибка `.field-error`. Фокус — синяя рамка + мягкое кольцо.
- **Секции форм.** В форме на `StyledFormMixin` задайте `fieldsets` со списками полей. Карточка расширится до `max-w-3xl`. Классы `.form-section` и `.form-section-title` оформляют секцию, `.form-section-grid` ставит короткие поля в две колонки с `sm`, а `.form-field-wide` даёт полю целую строку. Этот класс автоматически получают многострочные поля, флажки и переключатели, а также поля из `wide_fields`. Формсеты идут под секциями.
- **Выбор ученика.** `components/student_picker.html` дополняет обычный select. Классы `.student-picker-selection`, `.student-picker-results` и `.student-picker-option` оформляют выбранного ученика, список результатов и активный вариант. Стрелки перемещают выделение, Enter выбирает, Esc закрывает список.
- **Карточки:** `.card` (+ `.card-padded` для содержимого). Таблица на всю карточку — без padding.
- **Сортировка:** заголовок столбца списка — ссылка `.sort-link` со стрелкой `.sort-mark` (↕ можно, ↑/↓ текущая) и `aria-sort`; поле — `Column(sort=...)`, обычное поле модели сортируется само, вычисляемый столбец без `sort` — нет.
- **Таблицы:** `.sheet` внутри `.sheet-frame` (свой скролл, липкий заголовок) или `.sheet-boxed` (короткая таблица в карточке). В узких карточках `.sheet-compact` уменьшает отступы ячеек и разрешает перенос заголовков. Числа — `.sheet-num`. Первый столбец липкий — `.sheet-sticky-col`.
- **Бейджи:** `.badge` (нейтральный: архив, «вы»), `.badge-alert` (красный: тревога, долг — группа полная, накладка, должники), `.badge-warning` (янтарный: нужно действие — месяц не открыт, договор без подписи). Бейдж может быть ссылкой туда, где проблему решают (`<a class="badge …">`).
- **Аватар:** `components/avatar.html` (`.avatar` + `tint-N` по имени).
- **Заполненность:** `components/seat_bar.html` («8 из 12» + полоска, красная когда полная).
- **Меню навигации:** `.nav-link`, `.nav-link-current`, `.nav-heading`; вкладки — `.tab`, `.tab-current`.
- **Всплывающие меню:** `popupMenu()` (`static/js/menu.js`) + `.menu`, `.menu-item`, `.menu-item-danger`, `.menu-sep`; позиционируются `fixed`, после живого обновления закрыты.
- **Отметки посещаемости:** `.mark` + `.mark-present` (Б, зелёная), `.mark-absent` (Н, красная), `.mark-excused` (О, синяя); `.mark-note` — значок «отработано»; `.cell-off` — ячейка вне дат.
- **Расписание:** `.grid-block` + `tint-N` (направление), `.tint-booking` (бронь), `.tint-catchup` (отработка). Пустая клетка — быстрый переход к брони этого кабинета и получаса (`static/js/schedule.js`); карандаш у блока ведёт в обычную форму правки. Часы работы сетки — 08:30–20:30, данные за их пределами расширяют диапазон.
- **Ссылка на запись:** `.link`.
- **Доска (канбан):** `.board` (столбцы в ряд, прокрутка внутри), `.board-column` (+ `.board-column-over` при наведении перетаскиваемой карточки), `.board-column-title`, `.board-card`, `.board-empty`; перетаскивание — `static/js/board.js`, у каждой карточки то же самое в меню «⋯» (клавиатура, телефон). Пример — заявки (`waitlist/board_columns.html`).
- **Быстрый поиск (Ctrl+K):** кнопка `.search-trigger` вверху меню (и иконка в шапке телефона), окно `components/quick_search.html` (`.search-dialog`, `.search-hit`, `.search-group-label`, `.search-hint`, клавиши — `.kbd`); стрелки, Enter, Esc — `static/js/search.js`. Новый тип результатов — `register_search_provider` (`apps/ui/search.py`), с теми же правами, что и список раздела.
- **Иконки:** `{% load ui %}{% icon "name" "size-4" %}` — Tabler outline, локальные файлы `static/icons/` (новую добавить в `scripts/copy-vendor.mjs`). Иконка декоративна; у кнопки без текста — `aria-label`.

## Состояния и поведение
- **Пусто:** всегда объяснить, что здесь будет, и дать кнопку первого действия (`empty_state.html`).
- **Отказ правила** (сервис бросил `ValidationError`) в HTMX-фрагменте: ответ 200, фрагмент перерисован, сообщение `role="alert"` внутри него. **Плохие данные:** 400 + `HX-Reswap: none`. Глобальной подмены 4xx нет.
- **Живое обновление:** фрагмент с `ui/live_attrs.html` (`hx-swap="innerHTML settle:0ms"`), сообщение по WebSocket несёт только тему, данные — обычным запросом с проверкой прав. Если фокус внутри блока — плашка «Есть изменения · Обновить» (`ui/live_notice.html`).
- **Присутствие:** `ui/presence.html` — «Сейчас здесь» с аватарами.
- **Перезапись:** формы правки несут `record_version`; конфликт — ошибка формы «Запись изменил(а) … в …».
- **Подтверждение** опасного действия — `hx-confirm` / `confirm` у `RowAction`.
- **Сообщения после действия** — `components/messages.html` (успех зелёный, ошибка красная).
- **Сбой запроса на месте** (htmx: ошибка сервера, 403, нет сети) — общая красная плашка `#request-error` (`.request-error`, внизу справа, поверх окна) из `base.html`, текст ставит `static/js/feedback.js`: «не сохранено» для записи, «не удалось загрузить» для чтения; живые обновления её не показывают. Висит до закрытия.

## Адаптивность
- Телефон (375px): меню за кнопкой «Меню», формы в одну колонку, таблицы прокручиваются внутри своей рамки — **страница никогда не шире экрана**.
- 1024px: меню слева, карточки в одну колонку.
- 1280px+: карточки в две колонки.

## Делать / не делать
- ✅ Собирать из классов и шаблонов выше; одна `btn-primary` на блок.
- ✅ Семантические цвета (`text-muted`, `bg-accent-soft`, `text-danger`), не сырые `slate-500`/`blue-600`.
- ✅ Деньги — `format_sum` («690 000 сум»), даты — `d.m.Y`, время — `H:i`, числа в столбцах — `tabular-nums`.
- ✅ Проверять страницу в браузере под `ru` и на 375px.
- ❌ CDN (шрифты, иконки, скрипты) — всё лежит в `static/`.
- ❌ Второе боковое меню внутри раздела (только вкладки).
- ❌ Свой «прозрачный» стиль кнопки, свой цвет статуса, свой отступ карточки — есть готовые.
- ❌ Телефоны, деньги, номера договоров там, где роль их не видит (правила в `*/policy.py`), — даже в подсказках и экспорте.
- ❌ Больше одного `h1`; кнопка-иконка без `aria-label`.

## Тёмная тема (не сделана)
Если понадобится: добавить в `@theme` вторые значения тех же ролей (по образцу Linear Orbit / Minimalistic с freedesignmd.com, см. `research/07-freedesignmd.md`) и переключатель рядом с языком. Названия классов не меняются — шаблоны трогать не придётся, если они используют только семантические цвета.

## Печать (задача 30)
- Правила `@media print` — в `static/src/input.css`: меню, шапка, всплывающее окно, кнопки (`.btn`), живые уведомления и присутствие скрыты; карточки без теней; `.sheet-frame` без прокрутки, заголовок таблицы повторяется на каждой странице, строки не рвутся; закреплённые столбцы становятся обычными.
- **Делать:** прятать при печати отдельный элемент классом Tailwind `print:hidden`; кнопку «Печать» — через `page_header` с `printable=True` (или `<button data-print>`, обработчик `static/js/print.js`); широкую страницу (ведомость, расписание) оборачивать в `.print-landscape` (альбомный лист).
- **Не делать:** inline `onclick="print()"`, отдельные «версии для печати» страниц, свой класс `.no-print`.
