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

### Доступ
- Все экраны CRM защищены ролями (`apps/accounts/roles.py`).
- `/admin/` (Django admin) — инструмент обслуживания **только для суперпользователей**. Роль «Администратор» в CRM доступа туда не даёт.
- `locale/` — переводы (ru по умолчанию, en).
