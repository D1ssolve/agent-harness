# CommitVerdict 1.0.1 · Документация

[Первый запуск](../README.ru.md) · [English overview](../README.md) · [Справочник CLI](reference/cli.md) · [Версии](../CHANGELOG.md)

## От задачи до решения

1. **Есть готовое изменение.** Пройди [пример с временным репозиторием](project/VERIFICATION.md). В нём есть коммит, патч, сверка отчёта и проверка теста на заведомой ошибке.
2. **Нужен исполнитель.** Подготовь [зарегистрированное задание](guides/jobs.md). Профиль определяет права, команды и лимиты. Исполнитель предлагает изменение.
3. **Нужно решить, можно ли принять результат.** Найди [вердикт и SHA](reference/receipts.md). Если после проверки код изменился, проверь новую ревизию.

## Справочник оператора

| Вопрос | Раздел |
| --- | --- |
| Как запустить команду и прочитать код завершения? | [CLI](reference/cli.md) |
| Как связать критерий, файл и тест? | [Профиль v2, реестр и уровни риска](reference/policy.md) |
| Что делать при отказе или тайм-ауте? | [Отчёты и диагностика](reference/receipts.md) |
| Как оценить тесты и подключить формальные проверки? | [Калибровка, мутации, Z3 и Lean 4](guides/evaluation.md) |
| Где проходят границы доверия? | [Безопасность](../SECURITY.md) · [Схема P&ID](architecture/PID.md) |

## Интеграции

- [Python API](reference/python.md) — проверка коммита или патча и сверка отчёта без MCP.
- [CI и внешние системы](integrations/ci.md) — проверка точного SHA и сверка отчёта.
- [.NET](../integrations/dotnet/README.md) — требования к отчётам FsCheck и Stryker.NET.
- [Исполнители](integrations/executors.md) — профили Codex CLI, Claude Code, OpenCode и локального oMLX.
- [Hermes и OmO](integrations/hermes.md) — выбор проекта и диалог. [MCP](integrations/mcp.md) — ручная настройка сервера.

## Разработка и результаты

[Архитектура](../ARCHITECTURE.md) · [Решение ADR 0001](adr/0001-commitverdict.md) · [Участие в разработке](../CONTRIBUTING.md) · [Инструкции для агентов](../AGENTS.md)

[План и ограничения](project/ROADMAP.md) · [Проверки релиза](project/PROGRESS.md) · [Порядок проверки PR](project/PR.md) · [Публикация пакета](project/RELEASE.md)
