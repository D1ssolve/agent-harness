# Настройка MCP для CommitVerdict

[Документация](../README.md) · [Hermes и OmO](../integrations/hermes.md)

Эту страницу указывает [настройщик](../../commitverdict/setup_hermes.py), когда встречает вручную изменённый YAML. Сервер при инициализации сообщает имя `commitverdict`. В профиле Hermes он зарегистрирован под ключом `engineering`, который используют инструменты интеграции.

## Автоматическая настройка

Из корня доверенной копии запусти `python3 -I commitverdict/setup_hermes.py configure`. Скрипт создаёт частный профиль `.runtime/hermes-home` и отдельный домашний каталог `.runtime/hermes-user`. Он сохраняет резервную копию при изменении существующего JSON-совместимого профиля. Обычный YAML с ручными изменениями объединяй самостоятельно.

Установщик проекта закрепляет Hermes `v0.23.6` на ревизии `a6d60eda2aa6d0bf59189a79647ca8e35600a141`. Самому серверу CommitVerdict достаточно Python и окружения нужных проверок.

## Ручное объединение

Добавь недостающие ключи в `.runtime/hermes-home/config.yaml`. Сохрани другие серверы и настройки. Подставь абсолютные пути к интерпретатору, корню проекта, домашнему каталогу OmO и его исполняемому файлу. Не помещай секреты в YAML.

```yaml
security:
  allow_lazy_installs: false
mcp_servers:
  engineering:
    command: /absolute/path/to/python3
    args:
      - "-I"
      - /absolute/path/to/commitverdict/commitverdict/server.py
      - /absolute/path/to/commitverdict/.runtime/control
    trust: untrusted
    env:
      PATH: /usr/local/bin:/usr/bin:/bin
      COMMITVERDICT_OMO_HOME: /absolute/path/to/home
      COMMITVERDICT_OMO_BIN: /absolute/path/to/omo
```

Проверь соединение через `python3 -I commitverdict/setup_hermes.py cli mcp test engineering`. Успешный обмен подтверждает работу транспорта. Для приёмки задания нужны [проверки конкретного изменения](../reference/receipts.md).

## Задания и профили

- `CONTROL/jobs/NAME.json` — профиль, созданный оператором. `CONTROL/runs/RUN_ID` — снимок задания и результаты.
- `job_start` принимает имя зарегистрированного задания и необязательный `request_id`. Сохрани полученный `run_id` для `job_status`, `job_resume` и `job_cancel`.
- Привязка к текущей рабочей копии меняет доступный набор инструментов. Проверь описание через MCP перед вызовом.
- `skill_search` в подключённом профиле Hermes индексирует имена и описания доступных навыков через SQLite FTS5. Без FTS5 используй `skills_list`. Выбранный навык открывается через `skill_view`.
