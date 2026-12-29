# Архив экспериментов

[Документация Axiom](../README.md) · [Текущие проверки релиза](../project/PROGRESS.md) · [Повторяемые измерения](../guides/evaluation.md)

Здесь собраны материалы отдельных запусков. Их результаты относятся к указанным версиям, входам и окружениям. Для установки используй [текущий README](../../README.ru.md).

## Предыдущие измерения

| Что проверяли | Данные |
| --- | --- |
| Исполнители на публичной задаче wtui | [Codex](codex-wtui-live.json) · [OpenCode и oMLX](opencode-omlx-wtui-live.json) |
| Сессия OmO и проверка результата | [Отчёт](omo-live-acceptance-receipt.json) · [Замеры wtui](wtui-lean-benchmark.json) |
| Расход и пороги Hermes | [Фоновые вызовы](hermes-background-budget-live.json) · [Общий порог](hermes-shared-budget-live.json) · [Вспомогательная модель](gemma-auxiliary-pilot.json) |
| Локальные модели | [Go](local-omlx-small-go-suite.json) · [Пагинация](local-omlx-pagination.json) · [Повтор](local-omlx-pagination-retry.json) |
| Inkling | [Фикстуры](local-inkling-go-fixtures.json) · [Регрессии](local-inkling-go-regression.json) |
| Парные прогоны | [Формулировки](paired-briefs-2026-12-05.json) · [Зарегистрированная пара](registered-page-count.json) |

Соседние скрипты относятся к этим экспериментам. Некоторые требуют локальной конфигурации, Docker или авторизованного провайдера. Для автономного прогона используй `python3 -m axiom evaluate interlocks`.

## Документы до пересмотра структуры

Ссылки открывают [зафиксированную ревизию 42bf0882](https://github.com/D1ssolve/agent-harness/tree/42bf0882667655573c9a51f4d813d105ae740a21/docs). В ней сохранены старые имена, команды и результаты на дату эксперимента.

- [Журнал прототипа](https://github.com/D1ssolve/agent-harness/blob/42bf0882667655573c9a51f4d813d105ae740a21/docs/project/PROGRESS.md) и [первоначальные планы](https://github.com/D1ssolve/agent-harness/tree/42bf0882667655573c9a51f4d813d105ae740a21/docs/project).
- [Архитектурные решения 0001–0004](https://github.com/D1ssolve/agent-harness/tree/42bf0882667655573c9a51f4d813d105ae740a21/docs/adr) и [исследования](https://github.com/D1ssolve/agent-harness/tree/42bf0882667655573c9a51f4d813d105ae740a21/docs/research).
- [Полные протоколы испытаний](https://github.com/D1ssolve/agent-harness/tree/42bf0882667655573c9a51f4d813d105ae740a21/docs/evaluations) и [демонстрационные видео прототипа](https://github.com/D1ssolve/agent-harness/tree/42bf0882667655573c9a51f4d813d105ae740a21/docs/assets).
