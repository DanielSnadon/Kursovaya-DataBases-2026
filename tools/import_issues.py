import argparse
import csv
from pathlib import Path

import psycopg


def load(connection, path, actor, repo):
    # Проверяем форму всего файла до записи. Если бизнес-правило нарушено на любой строке,
    # внешняя транзакция откатит весь пакет, в том числе записи аудита.
    rows = []
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != ["title", "body"]:
            raise ValueError("Ожидаются два столбца: title,body")
        for line, row in enumerate(reader, 2):
            title = (row["title"] or "").strip()
            body = row["body"]
            if None in row or not 1 <= len(title) <= 160 or body is None or len(body) > 5000:
                raise ValueError(f"Строка {line}: неверный заголовок, описание или число полей")
            rows.append((line, title, body))
    connection.execute("SELECT set_config('app.actor_id', %s, true)", (str(actor),))
    for line, title, body in rows:
        try:
            connection.execute("SELECT write_issue(%s,%s,NULL,%s,%s,NULL)", (actor, repo, title, body))
        except psycopg.Error as error:
            raise ValueError(f"Строка {line}: база отклонила запись (SQLSTATE {error.sqlstate})") from error
    return len(rows)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Атомарная пакетная загрузка задач из CSV")
    parser.add_argument("file", type=Path)
    parser.add_argument("--actor", type=int, required=True)
    parser.add_argument("--repo", type=int, required=True)
    args = parser.parse_args()
    try:
        with psycopg.connect() as database:
            count = load(database, args.file, args.actor, args.repo)
    except ValueError as exc:
        parser.exit(1, f"{exc}\n")
    print(f"Добавлено задач: {count}")
