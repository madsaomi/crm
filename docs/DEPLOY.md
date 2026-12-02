# Установка CRM на сервер центра

Всё работает в Docker на одном компьютере-сервере в главном филиале. Данные не уходят в интернет: база, сканы договоров и резервные копии лежат только на этом сервере. Второй филиал подключается через VPN.

Что запускается (`docker-compose.prod.yml`):

| Служба | Что делает |
|---|---|
| `db` | PostgreSQL 16 — вся база CRM |
| `redis` | связь для «живого обновления» и «Сейчас здесь» |
| `web` | сама CRM (Daphne), при каждом запуске применяет обновления базы |
| `caddy` | HTTPS-вход: единственная служба, видимая из сети (порты 80 и 443) |
| `backup` | каждую ночь копирует базу и сканы в папку `backups` |

## 1. Что нужно

- Компьютер-сервер, который всегда включён: Linux (Ubuntu 22.04/24.04) или Windows с Docker Desktop. 4 ГБ памяти, 20 ГБ на диске (плюс место под копии).
- Docker и Docker Compose (`docker compose version` — 2.24 или новее).
- Постоянный адрес сервера в сети (например, `192.168.1.10`) — его закрепляет администратор сети на роутере.
- Git, чтобы забрать код: `git clone https://github.com/madsaomi/crm.git` (или скопировать папку проекта).

## 2. Настройки

В папке проекта:

```
cp .env.prod.example .env.prod
```

Откройте `.env.prod` и замените каждое значение:

- `DJANGO_SECRET_KEY` — длинная случайная строка. Получить: `python3 -c "import secrets; print(secrets.token_urlsafe(50))"`.
- `DJANGO_ALLOWED_HOSTS` — адреса, которые сотрудники вводят в браузере, через запятую, без `https://`: например `crm.local,192.168.1.10`.
- `DJANGO_CSRF_TRUSTED_ORIGINS` — те же адреса с `https://`: `https://crm.local,https://192.168.1.10`.
- `CRM_HOST` — те же адреса для Caddy, через «запятую с пробелом»: `crm.local, 192.168.1.10`.
- `POSTGRES_PASSWORD` — пароль базы (случайный, его никто не вводит руками).
- `BACKUP_AT`, `BACKUP_KEEP_DAYS` — во сколько делать копию (по ташкентскому времени) и сколько дней хранить.

`.env.prod` в git не попадает — храните его копию в надёжном месте: без него не открыть базу из резервной копии на новом сервере.

## 3. Первый запуск

```
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build
```

Проверить, что всё работает: `docker compose -f docker-compose.prod.yml ps` — все службы `running`.

Создать первого администратора (логин и пароль спросит):

```
docker compose -f docker-compose.prod.yml --env-file .env.prod exec web python manage.py createsuperuser
```

Дальше сотрудников заводят в самой CRM: «Справочники → Сотрудники».

## 4. Сертификат (один раз на каждом компьютере)

Caddy сам выпускает сертификаты для HTTPS внутри сети, без интернета. Чтобы браузер не ругался «соединение не защищено», каждый компьютер один раз доверяет корневому сертификату Caddy:

1. Забрать файл с сервера:
   ```
   docker compose -f docker-compose.prod.yml cp caddy:/data/caddy/pki/authorities/local/root.crt ./crm-root.crt
   ```
2. На каждом компьютере:
   - **Windows:** двойной щелчок по `crm-root.crt` → «Установить сертификат» → «Локальный компьютер» → «Поместить все сертификаты в следующее хранилище» → «Доверенные корневые центры сертификации».
   - **macOS:** открыть в «Связке ключей», в «Система», выставить «Всегда доверять».
   - **Android/iPhone:** отправить файл на телефон и установить как сертификат ЦС (в настройках безопасности).
3. Открыть в браузере `https://crm.local` (или `https://192.168.1.10`).

Сертификат хранится в томе `caddy_data`. Пока том не удалён, файл ставить заново не нужно — даже после обновлений.

Чтобы имя `crm.local` работало, администратор сети добавляет его в DNS роутера (или в файл `hosts` на компьютерах). Можно обойтись адресом `https://192.168.1.10`.

## 5. Второй филиал

Филиалы соединяются VPN (например, WireGuard на роутерах или на сервере) — его настраивает администратор сети. После этого сотрудники второго филиала открывают тот же адрес `https://192.168.1.10`. Порты 80/443 сервера **не** открывать в интернет.

## 6. Резервные копии

Служба `backup` каждый день в `BACKUP_AT` кладёт в папку `backups` рядом с проектом два файла:

- `db_ГГГГ-ММ-ДД_ЧЧММ.dump` — вся база;
- `media_ГГГГ-ММ-ДД_ЧЧММ.tar.gz` — сканы договоров.

Копии старше `BACKUP_KEEP_DAYS` дней удаляются. **Папка `backups` лежит на том же диске**, поэтому её нужно регулярно копировать на другой носитель (внешний диск, второй компьютер) — иначе поломка диска унесёт и базу, и копии.

Сделать копию прямо сейчас:

```
docker compose -f docker-compose.prod.yml --env-file .env.prod run --rm backup once
```

### Восстановление из копии

Сначала остановить CRM, потом восстановить, потом запустить (имена файлов — из папки `backups`):

```
docker compose -f docker-compose.prod.yml --env-file .env.prod stop web
docker compose -f docker-compose.prod.yml --env-file .env.prod run --rm backup restore db_2026-12-02_0200.dump media_2026-12-02_0200.tar.gz
docker compose -f docker-compose.prod.yml --env-file .env.prod start web
```

Восстановление заменяет всю базу и все сканы состоянием на момент копии. Раз в несколько месяцев стоит проверять восстановление на запасном компьютере.

## 7. Обновление CRM

```
git pull
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d --build
```

Перед обновлением полезно сделать копию (`run --rm backup once`). Обновления базы применяются сами при запуске `web`. После обновления сотрудники могут войти заново — это нормально.

## 8. Если что-то не так

- Журнал CRM: `docker compose -f docker-compose.prod.yml logs --tail 100 web`
- Журнал HTTPS: `docker compose -f docker-compose.prod.yml logs --tail 100 caddy`
- Журнал копий: `docker compose -f docker-compose.prod.yml logs --tail 20 backup`
- Перезапустить всё: `docker compose -f docker-compose.prod.yml --env-file .env.prod restart`
- «Bad Request (400)» в браузере — адрес не указан в `DJANGO_ALLOWED_HOSTS`; «CSRF verification failed» — адрес не указан в `DJANGO_CSRF_TRUSTED_ORIGINS`. Поправить `.env.prod` и выполнить `up -d`.
