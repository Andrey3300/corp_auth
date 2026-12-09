# Дополнительный корпоративный каталог ESI — тестовая версия

Эти разделы расширяют четыре базовых раздела MVP, но **по умолчанию отключены** (`CORPORATE_EXTENDED_ENABLED=0`). Это не полная версия SeAT: реализованы перечисленные ниже 29 основных GET-маршрутов; работа с действующим CCP, реальные игровые роли, объёмы и лимиты ещё не проверены. Сопоставление выполнено с зеркальной схемой для `X-Compatibility-Date: 2026-11-19` (SHA-256 `2fb6fe45c1e8f1830f97d86f266472bb1f237b58aa70d749b4ba8112ff5a1e04`), которая не является независимым подтверждением официальной спецификации. CCP может изменить условия или отказать в доступе.

## Включение и доступ

1. Сначала обеспечьте резервную копию, защиту сайта и проверку на тестовых, согласованных данных. В EVE Developers зарегистрируйте **весь корпоративный набор ниже** вместе с уже используемыми правами. Если также включён `PILOT_DATA_ENABLED=1`, нужен ещё полный [личный набор](PILOT_ESI_CATALOG.md#scopes-для-разрешения-в-eve-developers). Изменение регистрации может повлиять на действующие grants — заранее предусмотрите повторную авторизацию.
2. В существующий `.env` добавьте `CORPORATE_EXTENDED_ENABLED=1`, сохранив базу и ключи, и перезапустите только приложение. Для Docker Compose переменная также передаётся контейнеру. Если флаг не задан или равен `0`, новые разделы не собираются и их API недоступно; прежние зашифрованные данные не удаляются.
3. В разделе «Источники ESI» владелец источника заново авторизует **своего уже привязанного** персонажа. При включённом расширении авторизация источника запрашивает весь корпоративный набор ниже. Если включён и личный сбор, обычный вход, привязка и источник запрашивают также весь личный набор; его содержание показано до перехода в CCP. Альтернативный вход только для идентификации не запрашивает scopes. Отмена расширенных scopes на стороне CCP может потребовать повторного согласия источника. Отключение флага и последующий более узкий scoped-вход могут перевести старый широкий источник в состояние повторной авторизации, а не сохранить ложный статус готовности.
4. В «Доступ и роли» явно назначьте нужные новые категории корпоративным ролям для конкретной корпорации или группы. Права `Director` и других ранее созданных ролей **автоматически не расширяются**. Настроенный Superadmin после MFA имеет доступ ко всем **корпоративным** категориям, включая новые. Личные категории согласившихся по новым условиям персонажей доступны ему отдельно; прежние согласия сохраняют старые границы до нового обычного входа владельца через CCP. Доступ сайта, scopes источника и игровые роли — разные проверки.

Снимки и содержимое новых архивов шифруются тем же `EVE_TOKEN_KEY`; часть метаданных, идентификаторы, статусы, связи и старые базовые корпоративные записи могут храниться открыто. Ключ, база, WAL/SHM и резервные копии требуют защиты. Расширенные данные сохраняются бессрочно в рабочей базе; выключение флага их не удаляет. Бэкапы и возможный отзыв CCP-grant управляются отдельно. Не отправляйте в чат базу, ключи, полные ответы, cookie, токены и логи.

## Маршруты

`{corp_id}` сервер берёт только из доступной зарегистрированной корпорации, а не из произвольного URL; эти маршруты доступны только через фиксированный серверный каталог. Указанные роли — значения `x-required-roles` зеркала, **не** полный перечень условий и не утверждение, что роли перечислены как AND или OR; фактическое решение принимает ESI. `—` значит, что зеркало не указало список ролей, а не что роли точно не нужны. Персонаж может получить 403 несмотря на scope.

| Категория · раздел | GET путь | Scope | Страницы и хранение | Роли в зеркале |
|---|---|---|---|---|
| Кадры и роли · Учёт участников | `/corporations/{corp_id}/membertracking` | `esi-corporations.track_members.v1` | список; снимок | `Director` |
| Кадры и роли · Лимит участников | `/corporations/{corp_id}/members/limit` | `esi-corporations.track_members.v1` | скаляр; снимок | `Director` |
| Кадры и роли · Игровые роли участников | `/corporations/{corp_id}/roles` | `esi-corporations.read_corporation_membership.v1` | список; снимок | — |
| Кадры и роли · История игровых ролей | `/corporations/{corp_id}/roles/history` | `esi-corporations.read_corporation_membership.v1` | X-Pages; снимок | `Director` |
| Кадры и роли · Звания участников | `/corporations/{corp_id}/members/titles` | `esi-corporations.read_titles.v1` | список; снимок | `Director` |
| Кадры и роли · Корпоративные звания | `/corporations/{corp_id}/titles` | `esi-corporations.read_titles.v1` | список; снимок | `Director` |
| Корпоративные активы · Корпоративные активы | `/corporations/{corp_id}/assets` | `esi-assets.read_corporation_assets.v1` | X-Pages; снимок | `Director` |
| Корпоративные активы · Корпоративные чертежи | `/corporations/{corp_id}/blueprints` | `esi-corporations.read_blueprints.v1` | X-Pages; снимок | `Director` |
| Корпоративные активы · Дивизионы | `/corporations/{corp_id}/divisions` | `esi-corporations.read_divisions.v1` | объект; снимок | `Director` |
| Корпоративные активы · Журнал контейнеров | `/corporations/{corp_id}/containers/logs` | `esi-corporations.read_container_logs.v1` | X-Pages; снимок | `Director` |
| Производство и добыча · Производственные работы | `/corporations/{corp_id}/industry/jobs` | `esi-industry.read_corporation_jobs.v1` | X-Pages; наблюдённый архив | `Factory_Manager` |
| Производство и добыча · Лунные извлечения | `/corporation/{corp_id}/mining/extractions` | `esi-industry.read_corporation_mining.v1` | X-Pages; снимок | `Station_Manager` |
| Производство и добыча · Наблюдатели добычи | `/corporation/{corp_id}/mining/observers` | `esi-industry.read_corporation_mining.v1` | X-Pages; снимок | `Accountant` |
| Корпоративный рынок · Активные ордера | `/corporations/{corp_id}/orders` | `esi-markets.read_corporation_orders.v1` | X-Pages; снимок | `Accountant`, `Trader` |
| Корпоративный рынок · История ордеров | `/corporations/{corp_id}/orders/history` | `esi-markets.read_corporation_orders.v1` | X-Pages; наблюдённый архив | `Accountant`, `Trader` |
| Корпоративный рынок · Акционеры | `/corporations/{corp_id}/shareholders` | `esi-wallet.read_corporation_wallets.v1` | X-Pages; снимок | `Director` |
| Контакты и репутация · Корпоративные контакты | `/corporations/{corp_id}/contacts` | `esi-corporations.read_contacts.v1` | X-Pages; снимок | — |
| Контакты и репутация · Метки контактов | `/corporations/{corp_id}/contacts/labels` | `esi-corporations.read_contacts.v1` | список; снимок | — |
| Контакты и репутация · Отношения | `/corporations/{corp_id}/standings` | `esi-corporations.read_standings.v1` | X-Pages; снимок | — |
| Контакты и репутация · Медали | `/corporations/{corp_id}/medals` | `esi-corporations.read_medals.v1` | X-Pages; снимок | — |
| Контакты и репутация · Выданные медали | `/corporations/{corp_id}/medals/issued` | `esi-corporations.read_medals.v1` | X-Pages; снимок | `Director` |
| Контакты и репутация · Фракционные войны | `/corporations/{corp_id}/fw/stats` | `esi-corporations.read_fw_stats.v1` | объект; снимок | — |
| Инфраструктура · Производственные объекты | `/corporations/{corp_id}/facilities` | `esi-corporations.read_facilities.v1` | список; снимок | `Factory_Manager` |
| Инфраструктура · Таможни | `/corporations/{corp_id}/customs_offices` | `esi-planets.read_customs_offices.v1` | X-Pages; снимок | `Director` |
| Инфраструктура · Skyhooks | `/corporations/{corp_id}/structures/skyhooks` | `esi-structures.read_corporation.v1` | объект; снимок | `Station_Manager` |
| Инфраструктура · Sovereignty Hubs | `/corporations/{corp_id}/structures/sovereignty-hubs` | `esi-structures.read_corporation.v1` | объект; снимок | — |
| Проекты и бои · Последние корпоративные бои | `/corporations/{corp_id}/killmails/recent` | `esi-killmails.read_corporation_killmails.v1` | X-Pages; наблюдённый архив | `Director` |
| Проекты и бои · Корпоративные проекты | `/corporations/{corp_id}/projects` | `esi-corporations.read_projects.v1` | before/after; наблюдённый архив | — |
| Проекты и бои · Внештатные задания | `/corporations/{corp_id}/freelance-jobs` | `esi-corporations.read_freelance_jobs.v1` | before/after; наблюдённый архив | `Project_Manager` |

Архивы производственных работ, истории ордеров, боёв, проектов и внештатных заданий сохраняют только реально наблюдённые записи; запись с прежним ID обновляется. Они не восстанавливают отсутствовавшие в ESI данные, не гарантируют полноту при смещении страниц и не являются историей всех изменений. Данные без стабильного уникального ID, например журнал контейнеров и история ролей, хранятся только последним снимком; одинаковые действия нельзя надёжно различить задним числом. Активы, баланс и прочие текущие списки также не являются историей. У завершённых производственных работ и истории ордеров зеркало указывает окно в 90 дней, у логов контейнеров — семь; фактические ограничения CCP могут отличаться.

Сбор работает в отдельном фоновом потоке при включённых worker и флаге: не более двух готовых разделов на корпорацию за проход, затем ожидание; успешный раздел повторяется не раньше часа и срока кеша ESI. Текущий постраничный снимок ограничен 50 страницами и 50 000 записей, шифруемое значение — 16 МиБ; при превышении предыдущий снимок сохраняется. Архивные X-Pages читаются до пяти страниц за проход, cursor — до пяти запросов с непрозрачными указателями. Частичный сбор отмечается как частичный; изменения между страницами могут вызвать пропуски или отказ снимка. Валидация проверяет обязательные верхние поля и их типы, но не всю вложенную схему. 401/403 скрывает предыдущие результаты этого раздела до успешной проверки; при временных ошибках может показываться старая копия с предупреждением. Лимиты CCP, кеш и ошибки могут существенно замедлить сбор. Идентификаторы типов/мест не всегда разрешаются в имена.

Подробности отдельных наблюдателей добычи, Skyhooks, Sovereignty Hubs, участников проектов/заданий и полные корпоративные killmail пока **не** загружаются. В базовом разделе «Контракты» предметы и ставки известного контракта можно запросить по кнопке с правом `contracts` и существующим scope `esi-contracts.read_corporation_contracts.v1`; для ставок загружаются страницы до лимита 50. Кеш подробностей шифруется и обновляется не чаще часа; устаревшие контракты ESI может не отдавать. Это отдельный корпоративный запрос, не личный контракт пилота.

## Корпоративные scopes при включённом расширении

Ниже объединение пяти базовых и дополнительных scopes для регистрации. В текущем зеркале они относятся к чтению; некоторые разрешают read-only POST-поиски названий/координат, но игровые изменения этими функциями не выполняются. Это не доказательство охвата всех возможных read-only scopes и не гарантирует будущую семантику CCP.

```text
esi-assets.read_corporation_assets.v1
esi-contracts.read_corporation_contracts.v1
esi-corporations.read_blueprints.v1
esi-corporations.read_contacts.v1
esi-corporations.read_container_logs.v1
esi-corporations.read_corporation_membership.v1
esi-corporations.read_divisions.v1
esi-corporations.read_facilities.v1
esi-corporations.read_freelance_jobs.v1
esi-corporations.read_fw_stats.v1
esi-corporations.read_medals.v1
esi-corporations.read_projects.v1
esi-corporations.read_standings.v1
esi-corporations.read_starbases.v1
esi-corporations.read_structures.v1
esi-corporations.read_titles.v1
esi-corporations.track_members.v1
esi-industry.read_corporation_jobs.v1
esi-industry.read_corporation_mining.v1
esi-killmails.read_corporation_killmails.v1
esi-markets.read_corporation_orders.v1
esi-planets.read_customs_offices.v1
esi-structures.read_corporation.v1
esi-wallet.read_corporation_wallets.v1
```

Проверить состав набора из исходного кода без вывода секретов:

```powershell
.\.venv\Scripts\python.exe -c "from backend.corporate_catalog import EXTENDED_SCOPES; from backend.constants import MODULE_SCOPES; print('\n'.join(sorted(set(EXTENDED_SCOPES) | set(MODULE_SCOPES.values()))))"
```

Для объединения с личными правами добавьте `from backend.pilot_catalog import PILOT_SCOPES` и `| set(PILOT_SCOPES)`. Только одно серверное приложение с процесс-локальными блокировками и общими паузами поддерживается; распределённый limiter и нагрузочная проверка отсутствуют.
