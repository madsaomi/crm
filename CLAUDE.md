# CRM учебного центра — для Claude Code

- Порядок работы, статус и передача между агентами — `plans/README.md` (читать первым), `plans/STATUS.md`, `plans/HANDOFF.md`.
- Как устроен код и чего нельзя ломать — `plans/CONVENTIONS.md`.
- **Для всего интерфейса следуй `DESIGN.md`** (цвета, классы из `static/src/input.css`, рецепты страниц, «делать / не делать»).
- Отвечать пользователю по-русски. Мержить в `main` и пушить — только с его согласия.
- Проверки — в Docker: `docker compose exec -T web uv run ruff check .`, `... ruff format --check .`, `... python manage.py makemigrations --check --dry-run`, `... pytest -q`. Русский текст в файлах — только UTF-8, не через PowerShell.
