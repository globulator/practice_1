# Производственная практика: анализ журналов событий и данных сервиса

Вятский государственный университет, Институт математики и информационных систем.

Репозиторий содержит три кейса. В кейсах 1 и 2 анализируется синтетический журнал процесса закупок (1 000 заявок), в кейсе 3 – данные сервиса Pipster VPN. У каждого кейса есть свой `README.md` с подробностями, здесь только общая карта репозитория.

## Структура

```
.
├── case_1_anomalies/          Кейс 1. Поиск нетипичного поведения заявок на закупку
├── case_2_process_recovery/   Кейс 2. Восстановление процесса по журналу событий
├── case_3_hypotheses/         Кейс 3. Генерация продуктовых гипотез (Pipster VPN)
├── ИЗ_Бармин_А.Л.pdf          Индивидуальное задание
└── Знакомство_с_предприятием_Синаптик.md
```

В каждом кейсе:
- `task/` – исходное задание и входные данные;
- `Бармин_Отчёт_кейсN.pdf` – отчёт по кейсу;
- остальные файлы – код и результаты анализа.

## Кейсы

| Кейс | Что сделано | Основные файлы | Результат |
|---|---|---|---|
| [1. Аномалии](case_1_anomalies/) | Описано обычное поведение заявок, заданы 10 правил поиска аномалий, результат сверен с Isolation Forest | `case1_anomaly_detection.ipynb`, `anomalies.csv` | 88 отклонений в 80 заявках из 1 000 |
| [2. Восстановление процесса](case_2_process_recovery/) | Восстановлены активности, развилки, цикл возврата, 8 вариантов; ручная модель сопоставлена с Inductive Miner (pm4py) | `case2_process_discovery.ipynb`, `variants.csv`, `process_scheme.png`, `verify_numbers.py` | Одно начало, три окончания, три развилки, один цикл |
| [3. Гипотезы](case_3_hypotheses/) | Проверены 6 продуктовых гипотез по БД и логам инцидентов, выполнена приоритизация (ICE) | `step1…step4_*.py`, `*_report.txt` | Отчёты со статистикой по каждой гипотезе |

## Как проверить

**Кейс 1.** Открыть `case1_anomaly_detection.ipynb` (Jupyter или Google Colab) и выполнить все ячейки. Нужны Python 3, pandas, NumPy, scikit-learn. Входные данные – `task/students.csv`. Итоговый список аномалий сохраняется в `anomalies.csv` (поля `ProcessInstanceId`, `AnomalyType`, `Explanation`).

**Кейс 2.** Из папки `case_2_process_recovery/`:

```bash
pip install -r requirements.txt
jupyter notebook case2_process_discovery.ipynb   # выполнить все ячейки
python verify_numbers.py                         # независимая сверка чисел с summary.json по исходному CSV
```

`verify_numbers.py` не использует pandas, читает `task/students.csv` и сравнивает счётчики с `summary.json`. При расхождении завершается с ошибкой.

**Кейс 3.** Сырые данные (дамп БД и архивы логов, около 9,5 ГБ) в репозиторий не включены (`.gitignore`), поэтому полностью перезапустить шаги 1–3 без них нельзя. Что доступно проверяющему:
- готовые результаты: `step1_db_report.txt`, `db_deep_report.txt`, `logs_report.txt`, `logs_metrics_report.txt`;
- агрегаты по логам `logs_parsed_summary.json` – по ним полностью воспроизводится шаг 4;
- `schema.json` и `task/db_structure/` – структура таблиц БД (только заголовки, без данных).

Порядок запуска, если данные есть (из папки `case_3_hypotheses/`, нужен `duckdb`):

| Шаг | Скрипт | Входные данные | Результат |
|---|---|---|---|
| 1 | `step1_db_analysis.py` | `task/archive/` | `step1_db_report.txt` |
| 2 | `step2_logs_analysis.py` | `task/logs/` | `logs_report.txt`, `logs_parsed_summary.json` |
| 3 | `step3_db_deep_analysis.py` | `task/archive/` | `db_deep_report.txt` |
| 4 | `step4_logs_summary_metrics.py` | `logs_parsed_summary.json` | `logs_metrics_report.txt` |

Для кейса 3 дополнительно нужно положить сырые данные в `case_3_hypotheses/task/archive/` и `case_3_hypotheses/task/logs/`
