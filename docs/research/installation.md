# Локальная установка Hermes

Закреплён официальный релиз v0.23.6, commit `a6d60eda2aa6d0bf59189a79647ca8e35600a141`. На Mac установлен подходящий Homebrew Python 3.14.10. Системный python3 3.15.2 подходит для setup_hermes.py и stdio MCP-контроллера. Для зависимостей Hermes официальный установщик выбирает свой поддерживаемый интерпретатор. Сборка wheel/sdist обычным pip блокируется самим upstream. [Релиз](https://github.com/NousResearch/hermes-agent/releases/tag/v0.23.6) · [Ограничения сборки](https://github.com/NousResearch/hermes-agent/blob/v0.23.6/setup.py)

## Воспроизведение из корня рабочего каталога

```sh
python3 -I harness/setup_hermes.py configure
python3 -I harness/setup_hermes.py install
python3 -I harness/setup_hermes.py version
python3 -I harness/setup_hermes.py cli mcp test engineering
```

`configure` создаёт отдельный профиль в `.runtime/hermes-home`. При установке `git clone` забирает публичный тег во временный каталог. Проверка полного SHA предшествует checkout и выполнению исходников. Официальные стадии `python-deps` и `products` загружают зависимости по lockfile и собирают CLI. Сетевой доступ нужен к GitHub, реестрам зависимостей и официальным источникам инструментов PM. На этапе сборки домашним каталогом дочерних процессов служит `.runtime/hermes-user`. Cистемные prerequisites, браузер, desktop, computer-use и gateway отсутствуют в выбранных стадиях. Переход на следующий релиз требует проверки SHA, стадий загрузчика и MCP. [Установщик на закреплённой ревизии](https://github.com/NousResearch/hermes-agent/blob/v0.23.6/scripts/install.sh)

Для запуска Hermes используйте команду `cli` этого же скрипта, чтобы сохранить профиль, изолированный HOME и ограниченный набор переменных окружения. В рабочем профиле отсутствуют модель и API-ключи. `security.allow_lazy_installs: false` и `HERMES_DISABLE_LAZY_INSTALLS=1` отключают автоматическую установку плагинов каталога при запуске. [Реализация настройки](https://github.com/NousResearch/hermes-agent/blob/v0.23.6/hermes_cli/default_plugins.py)

Профиль хранит JSON-совместимую запись в YAML-файле. Она задаёт `mcp_servers.engineering.command` равным абсолютному пути интерпретатора, `args` равным списку `["-I", "<workspace>/harness/server.py", "<workspace>/.runtime/control"]`, а `trust` равным `untrusted`. Для самостоятельного слияния с вручную отредактированным YAML сохраните остальные ключи, добавьте эту запись и `security.allow_lazy_installs: false`. Перед заменой изменённого JSON-совместимого профиля и перед установочными стадиями скрипт создаёт приватную копию `config.<timestamp>.bak`. Одинаковый конфиг пропускается. Редактируемый человеком YAML произвольной формы сохраняется как есть. [MCP stdio и trust](https://github.com/NousResearch/hermes-agent/blob/v0.23.6/website/docs/user-guide/features/mcp.md)

## Проверка 2026-12-03

- `configure` завершился успешно на этом Mac. На временном профиле проверены приватный режим 0600, повторный запуск без перезаписи, backup перед изменением, сохранение пользовательских ключей и отказ от автоматической замены произвольного YAML.
- Проверены путь и аргументы stdio из реально созданного рабочего профиля. Конфигурация передаёт `-I`, путь сервера и каталог контроллера отдельными аргументами.
- В PATH отсутствует Hermes. Поиск исходников и дистрибутива в доступных каталогах разработки, Homebrew и пользовательском uv-кэше не нашёл Hermes. Для поддерживаемого установщика необходим закреплённый checkout с bundled assets.
- Вызов `install` дошёл до clone и завершился кодом 1. Git вернул 128 и сообщение `Could not resolve host: github.com`. Временная копия была убрана. `version` вернул код 1 с сообщением об отсутствующем CLI. Сборка upstream, загрузка MCP самим Hermes и пользовательский диалог пока требуют проверки в окружении с сетевым доступом либо с подготовленным полным checkout и его зависимостями.

## Интеграционный тест клиентской библиотеки Hermes

На Mac уже установлен официальный Python MCP SDK версии 2.3.0 в uv-окружении opensearch-mcp-server-py. Версия совпадает с зависимостью `mcp` закреплённого релиза Hermes. Использован исключительно SDK, его клиент запускался через Python с флагами `-IB` и пустым окружением с явно заданными PATH и приватным HOME. Процесс получил stdio command/args из созданного config.yaml. В PATH теста включён каталог установленного `omo` (`~/.bun/bin`). Код OpenSearch и сервер OpenSearch не запускались. [Зависимости Hermes](https://github.com/NousResearch/hermes-agent/blob/v0.23.6/pyproject.toml)

| Вызов SDK | Фактический ответ |
|---|---|
| `await ClientSession.initialize()` | Согласованный протокол MCP 2025-11-25 |
| `await client.list_tools()` | omo_health, job_start, job_status, job_cancel, job_resume |
| `await client.call_tool("omo_health", {})` | Протокол OmO 1, движок 2026.12.1-6, streaming=false, is_error=false |

Тест завершился кодом 0, проверял поле protocol, не вызывал модель. Он покрывает реальную цепочку SDK → MCP stdio → контроллер → OmO Native. Загрузку профиля и действия approval-механизма самим процессом Hermes нужно проверить после успешной установки.

## Установка пользователем на этом Mac

Штатная установка соответствует закреплённому SHA. После configure используются команды version и cli. В этом режиме обёртка берёт интерпретатор из facts.json текущего поколения пользовательской установки и команду запуска из --print-runtime-command. HERMES_INSTALL_STATE_DIR отделяет локальное состояние PM от установки. Проверены version, mcp test engineering и Kanban. [Результаты проверки](../evaluations/integration.md)

## Skill retrieval без отдельного сервиса

Обновите профиль через `python3 harness/setup_hermes.py refresh-omo` и начните новый чат Hermes. В существующем toolset `skills` появится `skill_search(query, limit=5)`. SQLite FTS5 работает в памяти процесса Hermes; внешний сервер, модель, векторная БД, контейнер и отдельные зависимости не требуются. Поиск наследует текущий разрешённый каталог Hermes, учитывая отключённые и перекрытые навыки; индексируются только имена и описания. Предпочтительны английские ключевые слова по операции и технологии; затем агент вызывает `skill_view` по подходящему имени. При отсутствии FTS5 используется обычный `skills_list`. Контейнеры задач остаются изолированными: весь общий каталог не монтируется внутрь контейнера. В маршруте `omo-native`, когда доступны `skill_search`, `skills_list` и `skill_view`, в провайдер передаётся инструкция поиска вместо стандартного списка навыков закреплённой версии Hermes. Остальные инструкции сохраняются. При неизвестном формате промпта, недоступном поиске или на другом провайдере штатный индекс остаётся; отдельных прав на инструменты поиск не выдаёт.

### Lean profile defaults

The launcher keeps a local, pseudonymous usage ledger by default; set `HARNESS_HERMES_USAGE=0` to disable it. New OmO profiles default to `auxiliary.background_review.enabled: false`; explicitly configured existing choices are preserved. The bounded direct workflow preserves native delegation policy without granting extra permissions. The existing restricted baseline retains its separate no-nested-agent guard. An optional local title-generation provider can be configured through Hermes' existing auxiliary settings; see [pilot and configuration](../evaluations/lean-workflow.md). Refresh uses `refresh-omo`; `connect-omo` resets the auxiliary provider selection.
