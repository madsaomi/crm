# Как устроены CRM внутри

## Открытые CRM/ERP
| Продукт | Бэкенд | Фронтенд | База | Прочее |
|---|---|---|---|---|
| **Twenty** | NestJS (TypeScript), GraphQL | React, TypeScript, Jotai | PostgreSQL (схема на каждое рабочее пространство) | Redis, очереди BullMQ, монорепо Nx, «движок метаданных» для своих объектов и полей; лицензия AGPL |
| **Odoo** | Python, своя ORM (класс Python → таблица) | своя библиотека OWL (с v15), раньше свой JS-фреймворк | только PostgreSQL | всё — модули (модели, виды, данные, контроллеры, статика) |
| **ERPNext / Frappe** | Python (Frappe), «DocType» описывает сущность один раз → таблица, форма, API, проверки | Frappe UI на Vue | MariaDB (PostgreSQL частично) | Redis (кэш, очереди RQ), фоновые воркеры |
| **Attio** (закрытый) | стек публично не раскрыт; упор на распределённую систему и «мгновенный» интерфейс | — | — | — |

## Наш стек на их фоне
| | Мы | Близкий аналог |
|---|---|---|
| Бэкенд | Django 5 (Python), сервисы с блокировками строк | Odoo, Frappe — тоже Python |
| Фронтенд | шаблоны Django + HTMX + Alpine + Tailwind | Unfold (тот же набор); Odoo/Frappe тоже рендерят с сервера |
| База | PostgreSQL 16 | Twenty, Odoo |
| Реальное время | Django Channels + Redis | Twenty: Redis; Frappe: Redis + socket |
| Фоновые задачи | пока нет | Twenty — BullMQ, Frappe — RQ |
| Развёртывание | Docker Compose на своём сервере | все поддерживают self-host |

**Вывод:** для внутренней CRM одного центра наш набор (Django + серверный рендер + HTMX) — «скучный» и надёжный выбор, как у Odoo/Frappe. React/GraphQL как у Twenty оправданы для продукта, который продают тысячам компаний с настраиваемыми объектами; нам это добавило бы второй язык, сборку фронтенда и отдельный API без выгоды.

## Что стоит добавить в стек позже (по мере надобности)
- **Фоновые задачи** (напоминания должникам, отчёты, рассылки в Telegram): Celery или более простые `django-q2` / `huey` на том же Redis (в SPEC уже упомянуто «позже redis/celery»).
- **Полнотекстовый поиск** для Ctrl+K: встроенный в PostgreSQL `SearchVector` + `pg_trgm` (без отдельного Elasticsearch).
- **Графики** для дашбордов: Chart.js (так делает Unfold) — локальный файл, без CDN.

## Источники
- [Twenty: архитектура](https://www.mintlify.com/twentyhq/twenty/developers/architecture) · [DeepWiki: Twenty](https://deepwiki.com/twentyhq/twenty) · [Обзор на DEV](https://dev.to/wonderlab/one-open-source-project-per-day-79-twenty-defining-the-modern-open-source-crm-alternative-to-2c1p)
- [Odoo: Architecture Overview](https://www.odoo.com/documentation/latest/developer/tutorials/server_framework_101/01_architecture.html)
- [Frappe: основы](https://docs.frappe.io/framework/user/en/basics) · [ERPNext — Википедия](https://en.wikipedia.org/wiki/ERPNext)
- [Attio Engineering: где в CRM техническая сложность](https://attio.com/engineering/blog/where-s-the-technical-challenge-in-crm-anyway-)
- [django-unfold](https://github.com/unfoldadmin/django-unfold)
