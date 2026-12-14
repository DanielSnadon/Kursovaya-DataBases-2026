from datetime import datetime, timezone

import psycopg


TOPICS = ["История изменений", "Поиск по задачам", "Список участников", "Проверка прав",
          "Уведомления о ревью", "Сортировка веток", "Сводка релиза", "Импорт данных"]


def one(connection, query, parameters=()):
    return connection.execute(query, parameters).fetchone()[0]


def seed(connection):
    # Фиксированный набор дат и состояний воспроизводит историю за несколько месяцев.
    # Метка организации обеспечивает повторный запуск без дублирования.
    connection.execute("SELECT pg_advisory_xact_lock(52026001)")
    existing = connection.execute("SELECT id FROM organizations WHERE slug='demo-forge'").fetchone()
    if existing:
        return existing[0]

    names = ["Мария Волкова", "Илья Лебедев", "Анна Орлова", "Роман Петров"]
    users = [
        one(connection, "INSERT INTO users (login,display_name) VALUES (%s,%s) RETURNING id", (f"forge-demo-{index}", name))
        for index, name in enumerate(names, start=1)
    ]
    org = one(connection, "SELECT create_organization(%s,'demo-forge','Учебная команда')", (users[0],))
    for user in users[1:]:
        connection.execute("SELECT add_org_member(%s,%s,%s)", (users[0], org, user))

    for number, name in enumerate(("backend", "frontend", "documentation", "release-tools"), start=1):
        repo = one(connection, "SELECT create_repository(%s,%s,%s,%s)", (users[0], org, name, "Демонстрационный проект"))
        for user, role in zip(users[1:], ("write", "write", "read")):
            connection.execute("SELECT set_repo_member(%s,%s,%s,%s)", (users[0], repo, user, role))

        connection.execute("""
            INSERT INTO issues (repository_id, author_id, title, body, state, created_at, closed_at)
            SELECT %s, (%s::bigint[])[1 + i %% 3], topics[1 + i %% cardinality(topics)] || ' #' || i,
                   'Воспроизвести на тестовом окружении', CASE WHEN i %% 5 = 0 THEN 'open' ELSE 'closed' END,
                   started, CASE WHEN i %% 5 <> 0 THEN started + (i %% 50 + 1) * interval '1 hour' END
            FROM generate_series(1, 320) AS g(i)
            CROSS JOIN LATERAL (SELECT timestamptz '2026-03-01 09:00+00' + (i %% 120) * interval '1 day' AS started,
                                       %s::text[] AS topics) AS payload
        """, (repo, users, TOPICS))

        base = f"{number * 1000:040x}"
        january = datetime(2026, 3, 1, 9, tzinfo=timezone.utc)
        connection.execute("SELECT import_commit(%s,%s,%s,'Старт проекта',%s,ARRAY[]::text[])", (users[0], repo, base, january))
        connection.execute("SELECT advance_branch(%s,%s,'main',NULL,%s)", (users[0], repo, base))

        # Часть исторических PR успешно принята, часть закрыта, остальные ждут решения.
        # При принятии следующий PR основывается на новом коммите main.
        for change in range(1, 13):
            stamp = datetime(2026, 3 + (change - 1) // 3, 1 + change % 3, 10, tzinfo=timezone.utc)
            author = users[1 + change % 2]
            tip = f"{number * 1000 + change:040x}"
            feature = f"feature/{change}"
            connection.execute("SELECT import_commit(%s,%s,%s,%s,%s,%s::text[])", (author, repo, tip, TOPICS[change % len(TOPICS)], stamp, [base]))
            connection.execute("SELECT create_branch(%s,%s,%s,%s)", (author, repo, feature, tip))
            pull = one(connection, "SELECT open_pull(%s,%s,%s,%s,'main')", (author, repo, TOPICS[change % len(TOPICS)], feature))
            connection.execute("UPDATE pull_requests SET created_at=%s WHERE id=%s", (stamp, pull))
            if change % 4:
                decision = "changes_requested" if change % 4 == 3 else "approved"
                connection.execute("""
                    INSERT INTO reviews (pull_id,reviewer_id,revision,decision,reviewed_at)
                    VALUES (%s,%s,1,%s,%s::timestamptz + interval '4 hours')
                """, (pull, users[0], decision, stamp))
            if change % 4 == 1:
                connection.execute("SELECT merge_pull(%s,%s)", (users[0], pull))
                connection.execute("UPDATE pull_requests SET merged_at=%s::timestamptz + interval '6 hours' WHERE id=%s", (stamp, pull))
                base = tip
            elif change % 4 == 3:
                connection.execute("SELECT close_pull(%s,%s)", (author, pull))

    connection.execute("SELECT refresh_project_monthly()")
    return org


if __name__ == "__main__":
    with psycopg.connect() as database:
        print(f"Демонстрационная организация: {seed(database)}")
