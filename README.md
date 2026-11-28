# CRM учебного центра

Требования и план — в [SPEC.md](SPEC.md). Всё работает локально, без облачных сервисов.

## Стек
Django 5 · PostgreSQL 16 · HTMX + Alpine.js + Tailwind (файлы лежат в `static/`, без CDN) · Docker Compose.

## Запуск (Docker)
```powershell
Copy-Item .env.example .env   # и поменять пароли
docker compose up --build
docker compose run --rm web python manage.py createsuperuser
```
Открыть http://127.0.0.1:8000. Переводы компилируются при старте контейнера.

## Тесты
```powershell
docker compose run --rm web pytest
```
Без Docker (быстрый прогон на SQLite, только для тестов):
```powershell
$env:TEST_DATABASE_URL = "sqlite:///:memory:"; uv run pytest
```

## Фронтенд
Готовые `static/vendor/*.js` и `static/css/app.css` лежат в репозитории — серверу Node.js не нужен.
После правки шаблонов пересобрать CSS:
```powershell
npm install
npm run build
```

## Устройство
- `config/settings/{base,dev,prod,test}.py` — настройки, секреты из `.env`.
- `apps/accounts` — сотрудники и роли.
  - `roles.py` — роли и единственное место решений о доступе: `can_act_as(user, Role.MANAGER)` (админ проходит всё), `is_admin`, `user_role`.
  - `access.py` — охрана вьюх: `@role_required(Role.MANAGER)` и `RoleRequiredMixin` (`allowed_roles = (...)`).
- `apps/core` — только общие абстракции:
  - `models.py` — `AuditedModel`, базовый класс для всех сущностей: даты, архив вместо удаления (`archive(by=...)`, `restore(by=...)`; `delete()` запрещён, `hard_delete()` — только для обслуживания), история изменений с автором и причиной (`save_as(user, reason=...)`). `Model.objects` не видит архив, `Model.all_objects.archived()` — видит.
  - `admin.py` — `AuditedModelAdmin`: «удалить» = в архив, действие «восстановить», фильтр по архиву.
  - `checks.py` — системная проверка `core.E001`.
- `apps/dashboard` — главная страница.
- `apps/catalog` — справочники: филиалы, кабинеты, направления, уровни, учебники (`/references/`).
- `apps/staff` — экраны сотрудников (`/staff/`): список, добавление, редактирование, смена пароля, отключение. Сотрудников не удаляют — их отключают.
- `apps/ui` — общие экраны: список с поиском/фильтрами/архивом (`ArchivableListView`, свой поиск — `get_search_condition`), карточка записи (`ArchivableDetailView`, `ui/detail.html`), формы (`WriteCreateView`/`WriteUpdateView`; форма + строки-дети — `InlineFormsetMixin` с `ArchivingInlineFormSet`: удалённая строка уходит в архив), POST-действия «в архив» / «восстановить» (HTMX + обычный POST).
  - URL раздела — одной строкой через `apps.ui.urls.archivable_urls`; свои вьюхи передаются как `create_view=`, `update_view=`, `archive_view=`, `restore_view=`, `detail_view=`. Это наследники стандартных, унаследовавшие класс раздела (модель, `url_prefix`, роли); `archivable_urls` их не переопределяет, а при расхождении со списком падает при старте. Имена URL строятся из `url_prefix = "namespace:name"` (`apps/ui/routing.py`).
  - `history.py` — `history_entries(*records)`: «кто, когда, поле: было → стало» для любой модели с историей; показывается компонентом `components/history.html`.
  - `navigation.py` — ссылки в шапке: каждое приложение регистрирует свою в `AppConfig.ready()` с ролями, которым раздел открыт (`register_header_link`).
- `apps/students` — ученики, контакты, семьи (`/students/`). Телефоны хранятся цифрами (`phones.py`: узбекские — 9 цифр), поиск по ФИО и любому номеру в любом формате (`search.py`). Новая семья создаётся из формы ученика (поле «Или создать новую семью»).
- `apps/comments` — лента комментариев к любой записи. Карточка записи подключает её примесью `CommentFeedMixin` (`host.py`: кто комментирует — `comment_roles`, по умолчанию `write_roles`; лента в контексте, комментарии в истории), а адреса — `comment_urls("students", host_view=StudentDetailView)`; права для карточки и для POST-адресов берутся из одной вьюхи. Архивировать комментарий может только автор или администратор (`policy.py`). `GenericRelation` на записях нет намеренно (каскадное удаление).
- `templates/components/` — общие куски интерфейса (заголовок страницы, поле формы, сообщения, пустое состояние, пункт меню). Цвета — токены в `static/src/input.css` (`bg-ink`, `text-muted`, `text-danger`, `text-success`…), кнопки и поля — классы `.btn`, `.btn-primary`, `.btn-danger`, `.input`, `.field-label`, `.card`.

### Права на экранах
На разделе задаются `read_roles` (кто открывает списки и карточки, по умолчанию — любой сотрудник) и `write_roles` (кто добавляет, меняет, архивирует, по умолчанию `(Role.ADMIN,)`). Справочники и сотрудники: читать — любой сотрудник, менять — администратор. Ученики: читать — администратор, менеджер, саппорт; менять и комментировать — администратор и менеджер; преподавателю раздел пока закрыт (403, свои ученики — на шаге 4). Свою роль и свою учётную запись администратор изменить/отключить не может (`apps/staff/policy.py`).

### Сотрудники и филиалы
Связь хранится на филиале: `Branch.staff` (у сотрудника — `user.branches`, только чтение). Менять — через `apps.catalog.services.set_staff_branches(user, branches)`: так изменения попадают в историю филиала. Запись через `user.branches.set()` запрещена (понятная ошибка вместо падения внутри django-simple-history).

### Доступ
- Все экраны CRM защищены ролями (`apps/accounts/roles.py`).
- `/admin/` (Django admin) — инструмент обслуживания **только для суперпользователей**. Роль «Администратор» в CRM доступа туда не даёт.
- `locale/` — переводы (ru по умолчанию, en).
