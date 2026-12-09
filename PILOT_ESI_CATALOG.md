# Каталог личных ESI-разделов этапа 3А

Это инвентаризация **реализованных** запросов тестовой версии, а не гарантия всех возможностей CCP. 45 основных запросов и 16 видов подробностей сопоставлены с зеркальной копией ESI OpenAPI для даты совместимости `2026-11-19` (SHA-256 файла `2fb6fe45c1e8f1830f97d86f266472bb1f237b58aa70d749b4ba8112ff5a1e04`); некоторые фрагменты сверены с официальной схемой. Это не независимое подтверждение полной идентичности зеркала официальной схеме. Реальная выдача CCP, регистрация scopes и полный live-поток ещё не проверены. При запросах задаётся `X-Compatibility-Date: 2026-11-19`; официальная схема: https://esi.evetech.net/meta/openapi.json.

45 основных запросов ниже — `GET`; у подробностей есть ещё два явно ограниченных **read-only POST** для поиска названий и координат активов. Они не меняют игру. История накапливается локально при работающем сервисе до отвязки или явного удаления; она не содержит того, что уже недоступно через ESI. Данные с пометкой «снимок» отражают только последнюю принятую выборку, а архивная запись с тем же ID обновляется при повторном получении; это не журнал всех промежуточных изменений. При 401/403, превышении ограничений, истечении кеша во время страниц или неполном ответе раздел может быть недоступен либо частичен. Личные данные и токены зашифрованы в рабочей базе; идентификаторы, даты, статусы и метаданные не все зашифрованы.

| Категория / раздел | Путь GET от `/characters/{character_id}/` | Scope | Страницы; мин. интервал; хранение |
|---|---|---|---|
| Личные финансы · Баланс | `wallet` | `esi-wallet.read_character_wallet.v1` | скаляр; 15 мин.; снимок |
| Личные финансы · Журнал кошелька | `wallet/journal` | `esi-wallet.read_character_wallet.v1` | X-Pages; 60 мин.; архив |
| Личные финансы · Рыночные сделки | `wallet/transactions` | `esi-wallet.read_character_wallet.v1` | from_id (включая границу); 60 мин.; архив |
| Личные активы · Активы | `assets` | `esi-assets.read_assets.v1` | X-Pages; 60 мин.; снимок |
| Личные активы · Чертежи | `blueprints` | `esi-characters.read_blueprints.v1` | X-Pages; 60 мин.; снимок |
| Личные активы · Логова наёмников | `structures/mercenary-dens` | `esi-structures.read_character.v1` | объект; 60 мин.; снимок |
| Личные активы · Лицензии SKINR | `cosmetics/skinr` | `esi.cosmetic.char:read` | объект; 60 мин.; снимок |
| Личные активы · Компоненты SKINR | `cosmetics/skinr/components` | `esi.cosmetic.char:read` | объект; 60 мин.; снимок |
| Личная почта · Почта | `mail` | `esi-mail.read_mail.v1` | last_mail_id; 15 мин.; архив |
| Личная почта · Метки почты | `mail/labels` | `esi-mail.read_mail.v1` | объект; 60 мин.; снимок |
| Личная почта · Почтовые рассылки | `mail/lists` | `esi-mail.read_mail.v1` | список; 60 мин.; снимок |
| Контакты и отношения · Контакты | `contacts` | `esi-characters.read_contacts.v1` | X-Pages; 60 мин.; снимок |
| Контакты и отношения · Метки контактов | `contacts/labels` | `esi-characters.read_contacts.v1` | список; 60 мин.; снимок |
| Контакты и отношения · Отношения | `standings` | `esi-characters.read_standings.v1` | список; 60 мин.; снимок |
| Контакты и отношения · Списки доступа | `access-lists` | `esi-access.read_lists.v1` | объект; 60 мин.; снимок |
| Контакты и отношения · Уведомления о контактах | `notifications/contacts` | `esi-characters.read_notifications.v1` | список; 60 мин.; архив |
| Навыки и клоны · Навыки | `skills` | `esi-skills.read_skills.v1` | объект; 60 мин.; снимок |
| Навыки и клоны · Очередь навыков | `skillqueue` | `esi-skills.read_skillqueue.v1` | список; 60 мин.; снимок |
| Навыки и клоны · Атрибуты | `attributes` | `esi-skills.read_skills.v1` | объект; 60 мин.; снимок |
| Навыки и клоны · Клоны | `clones` | `esi-clones.read_clones.v1` | объект; 60 мин.; снимок |
| Навыки и клоны · Активные импланты | `implants` | `esi-clones.read_implants.v1` | список; 60 мин.; снимок |
| Активность · Личные контракты | `contracts` | `esi-contracts.read_character_contracts.v1` | X-Pages; 60 мин.; архив |
| Активность · Активные ордера | `orders` | `esi-markets.read_character_orders.v1` | список; 60 мин.; снимок |
| Активность · История ордеров | `orders/history` | `esi-markets.read_character_orders.v1` | X-Pages; 60 мин.; архив |
| Активность · Производственные работы | `industry/jobs` | `esi-industry.read_character_jobs.v1` | список; 60 мин.; архив |
| Активность · Внештатные задания | `freelance-jobs` | `esi-characters.read_freelance_jobs.v1` | объект; 60 мин.; снимок |
| Активность · Операции наёмников | `mercenary-tactical-operations` | `esi-activities.read_character.v1` | объект; 60 мин.; снимок |
| Активность · Военные кампании | `military-campaigns/objectives` | `esi.activity.char:read` | before/after (непрозрачный курсор); 60 мин.; архив |
| Активность · Размещения Paragon Hub | `paragon-hub/skinr` | `esi.cosmetic.char:read` | before/after (непрозрачный курсор); 60 мин.; архив |
| Активность · Журнал добычи | `mining` | `esi-industry.read_character_mining.v1` | X-Pages; 60 мин.; архив |
| Активность · Сохранённые фиттинги | `fittings` | `esi-fittings.read_fittings.v1` | список; 60 мин.; снимок |
| Активность · Календарь | `calendar` | `esi-calendar.read_calendar_events.v1` | from_event; 60 мин.; архив |
| Активность · Исследования агентов | `agents_research` | `esi-characters.read_agents_research.v1` | список; 60 мин.; снимок |
| Активность · Уведомления EVE | `notifications` | `esi-characters.read_notifications.v1` | список; 60 мин.; архив |
| Активность · Последние убийства и потери | `killmails/recent` | `esi-killmails.read_killmails.v1` | X-Pages; 60 мин.; архив |
| Местоположение · Статус в сети | `online` | `esi-location.read_online.v1` | объект; 15 мин.; снимок |
| Местоположение · Местоположение | `location` | `esi-location.read_location.v1` | объект; 15 мин.; снимок |
| Местоположение · Текущий корабль | `ship` | `esi-location.read_ship_type.v1` | объект; 15 мин.; снимок |
| Местоположение · Флот | `fleet` | `esi-fleets.read_fleet.v1` | объект; 15 мин.; снимок |
| Местоположение · Усталость от прыжков | `fatigue` | `esi-characters.read_fatigue.v1` | объект; 60 мин.; снимок |
| Карьера · Фракционные войны | `fw/stats` | `esi-characters.read_fw_stats.v1` | объект; 60 мин.; снимок |
| Карьера · Игровые роли | `roles` | `esi-characters.read_corporation_roles.v1` | объект; 60 мин.; снимок |
| Карьера · Корпоративные звания | `titles` | `esi-characters.read_titles.v1` | список; 60 мин.; снимок |
| Карьера · Медали | `medals` | `esi-characters.read_medals.v1` | список; 60 мин.; снимок |
| Карьера · Очки лояльности | `loyalty/points` | `esi-characters.read_loyalty.v1` | список; 60 мин.; снимок |

Для `industry/jobs` задаётся `include_completed=true`; в сопоставленной схеме завершённые работы ограничены 90 днями. Она указывает 30 дней для журнала кошелька и добычи, 90 дней для истории ордеров и последних боёв; личные контракты — не старше 30 дней или `in_progress`. Старый блог CCP о добыче упоминает 90 дней, поэтому фактическую выдачу нужно проверить. Календарь без курсора начинает со следующих событий, а не с начала игровой истории. Списки доступа включают только те, где персонаж является Manager или Admin, а не все списки, участником которых он состоит.

Почта: заголовки постепенно дочитываются назад, тела загружаются отдельно в фоне и по запросу пользователя. Содержимое и исходная разметка показываются как текст, а не исполняемый HTML; длинное письмо сокращается после 100 000 символов с предупреждением. Для cursor-маршрутов непрозрачные `before`/`after` не декодируются: повтор из старой страницы `before` не заменяет сохранённую запись, а новый ответ `after` обновляет её. Объектные снимки проверяются на обязательные поля верхнего уровня сопоставленной схемы; вложенные поля полностью не валидируются. Для актуальных постраничных снимков действует предел **50 страниц**; сбор также ограничен 50 000 записей, 16 МиБ на шифруемое значение и примерно 60 секундами на цикл. При достижении ограничений выборка может быть частичной или не принятой. Архивные X-Pages обходятся до пяти страниц за цикл с контрольной первой страницей; `from_id`, почта и cursor — до пяти запросов за цикл. Реальная скорость зависит от кеша, доступности, ошибок и лимитов, а данные могут меняться во время обхода. Локальный архив не восстанавливает то, что исчезло до подключения или во время простоя.

### Дополнительные подробности

Доступ к подробностям и предыдущим версиям проверяется так же, как доступ к родительской категории. Сервер принимает только идентификатор из уже полученного родителя, а не произвольный путь или хеш. После отказа 401/403 старое содержимое скрыто до нового успешного ответа. При обычной временной ошибке ранее сохранённые данные могут показываться с предупреждением. 10 видов подробностей постепенно ставятся в очередь при сохранении родительских записей и загружаются в фоне не более одной детали на персонажа за цикл; очередь старого архива также достраивается ограниченными порциями. Большая очередь, кеш, ошибки и окна ESI могут сильно задержать загрузку. Предыдущие значения деталей сохраняются зашифрованными при изменении и доступны на странице постранично, пока доступен родитель. Это только реально полученные версии, не полная история изменений; для исчезнувшего из текущего снимка родителя сохранённая деталь остаётся в базе, но через страницу недоступна.

| Подробности | Метод и путь | Scope и условия |
|---|---|---|
| Предметы и ставки личного контракта | `GET /characters/{character_id}/contracts/{id}/items`, `.../bids` | `esi-contracts.read_character_contracts.v1`; ставки только для аукциона |
| Событие и приглашённые | `GET /characters/{character_id}/calendar/{id}`, `.../attendees` | `esi-calendar.read_calendar_events.v1` |
| Состав списка доступа | `GET /characters/{character_id}/access-lists/{id}` | `esi-access.read_lists.v1`; только известные управляемые списки |
| Участие во внештатном задании | `GET /characters/{character_id}/freelance-jobs/{id}/participation` | `esi-characters.read_freelance_jobs.v1` |
| Операция и логово наёмников | `GET /characters/{character_id}/mercenary-tactical-operations/{id}`, `.../structures/mercenary-dens/{id}` | соответственно `esi-activities.read_character.v1` и `esi-structures.read_character.v1` |
| Участие в цели кампании | `GET /characters/{character_id}/military-campaigns/objectives/{id}` | `esi.activity.char:read` |
| Подробности боя | `GET /killmails/{id}/{hash}` | публичный запрос, но ID и хеш берутся только из разрешённой личной записи; локальный минимум между обновлениями — 30 дней |
| Пользовательское название и координаты актива | `POST /characters/{character_id}/assets/names`, `.../assets/locations` | `esi-assets.read_assets.v1`; только по кнопке, известный ID; название только для singleton. Результат может быть пустым, координаты в ангаре обычно нулевые |
| Структура размещения актива | `GET /universe/structures/{id}` | отдельно `esi-universe.read_structures.v1`, только по кнопке для `location_id` из полученного актива с `location_type=other`; ESI может отказать. Это не гарантия, что любое такое местоположение — структура |
| Флот: настройки, участники, крылья и отряды | `GET /fleets/{id}`, `.../members`, `.../wings` | `esi-fleets.read_fleet.v1`; только по кнопке для `fleet_id` текущего снимка пилота. Дополнительно могут требоваться игровые роли флота |

У деталей флота локальный минимум — 60 секунд, у остальных — один час, кроме боя с минимумом 30 дней; заголовки и ошибки могут увеличить интервал. Эти 16 detail-методов в сопоставленной схеме не объявляют постраничный параметр `page`; неожиданный заголовок `X-Pages` больше 1 приводит к отказу, а не к сохранению первой страницы как полного ответа. Ранее полученная активом структура не разрешает запрашивать любые другие ID. Автоматического перебора структур нет: отдельный scope `esi-search.search_structures.v1` и строковый поиск не реализованы. CCP отдельно предупреждала против использования поиска для массового обнаружения структур: https://developers.eveonline.com/blog/article/the-esi-api-is-a-shared-resource-do-not-abuse-it. Имена типов, станций и другие справочники могут оставаться числовыми ID.

Общедоступная биография и история корпораций (`GET /characters/{id}`, `GET /characters/{id}/corporationhistory`) доступны на странице **видимого** пилота по кнопке без личного scope. Сервер повторно проверяет видимость, хранит шифрованный кеш минимум 24 часа и ограничивает частоту обращений. Названия до 250 известных корпораций/альянсов дополняются через read-only `POST /universe/names`; недоступное имя остаётся ID. Эти сведения не доказывают текущее членство в корпорации и не открывают личные категории. Кеш удаляется при отвязке либо когда исчезает последний снимок состава для не привязанного персонажа; резервные копии не очищаются.

### Scopes для разрешения в EVE Developers

При `PILOT_DATA_ENABLED=1` и выключенных корпоративных расширениях обычный вход, привязка и авторизация источника запрашивают объединение личного каталога и пяти корпоративных scopes ниже — пользователь подтверждает полный набор в CCP либо отменяет его. Это не превращает персонажа в корпоративный источник автоматически. Резервный вход только для идентификации не запрашивает новые права. При отдельном `CORPORATE_EXTENDED_ENABLED=1` к полному запросу добавляются дополнительные корпоративные scopes из [корпоративного каталога](CORPORATE_ESI_CATALOG.md). Изменение scopes регистрации может потребовать повторной авторизации существующих источников.

```text
esi-access.read_lists.v1
esi-activities.read_character.v1
esi-assets.read_assets.v1
esi-calendar.read_calendar_events.v1
esi-characters.read_agents_research.v1
esi-characters.read_blueprints.v1
esi-characters.read_contacts.v1
esi-characters.read_corporation_roles.v1
esi-characters.read_fatigue.v1
esi-characters.read_freelance_jobs.v1
esi-characters.read_fw_stats.v1
esi-characters.read_loyalty.v1
esi-characters.read_medals.v1
esi-characters.read_notifications.v1
esi-characters.read_standings.v1
esi-characters.read_titles.v1
esi-clones.read_clones.v1
esi-clones.read_implants.v1
esi-contracts.read_character_contracts.v1
esi-contracts.read_corporation_contracts.v1
esi-corporations.read_corporation_membership.v1
esi-corporations.read_starbases.v1
esi-corporations.read_structures.v1
esi-fittings.read_fittings.v1
esi-fleets.read_fleet.v1
esi-industry.read_character_jobs.v1
esi-industry.read_character_mining.v1
esi-killmails.read_killmails.v1
esi-location.read_location.v1
esi-location.read_online.v1
esi-location.read_ship_type.v1
esi-mail.read_mail.v1
esi-markets.read_character_orders.v1
esi-skills.read_skillqueue.v1
esi-skills.read_skills.v1
esi-structures.read_character.v1
esi-universe.read_structures.v1
esi-wallet.read_character_wallet.v1
esi-wallet.read_corporation_wallets.v1
esi.activity.char:read
esi.cosmetic.char:read
```

Смешанные или изменяющие разрешения не включены. Наличие scope не гарантирует данные, доступность endpoint, игровую роль или доступ к чужому персонажу. Кроме указанных, прочие вложенные endpoints ESI, обнаружение произвольных флотов, поиск и полные справочники не реализованы.

**Важно о полноте:** в сопоставленной схеме есть и другие разрешения для запросов на чтение, которые эта версия пока **не запрашивает и не реализует**: `esi-alliances.read_contacts.v1` (контакты альянса), `esi-markets.structure_markets.v1` (ордера доступной структуры) и `esi-search.search_structures.v1` (поиск структур). Также не включён `esi-planets.manage_planets.v1`: несмотря на название, в зеркале он связан только с двумя GET для списка и деталей планетарных колоний; [старое обсуждение описания разрешения](https://forums.eveonline.com/t/esi-question-on-scope-vs-controller/17655) тоже указывает на чтение. Это не подтверждает текущее полное действие scope за пределами зеркала. Мы не утверждаем, что он смешанный, но пока не запрашиваем его и не собираем колонии до отдельной проверки действующих условий CCP. Для всех четырёх нужны собственные сценарии и правила доступа. Каталог поэтому не является полным перечнем всех возможных прав на чтение ESI.
