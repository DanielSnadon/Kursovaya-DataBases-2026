import os
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from time import monotonic, sleep
from tempfile import TemporaryDirectory
from pathlib import Path

import psycopg
from fastapi.testclient import TestClient

from app.main import app
from app.reports import REPORTS
from tools.common import SCHEMA, run_sql, temporary_database
from tools.import_issues import load
from tools.seed import one, seed


BASE, TIP_A, TIP_B, INVALID = (f"{number:040x}" for number in range(1, 5))
STAMP = "2026-03-01T10:00:00Z"


def check_migration(connection):
    run_sql(connection, SCHEMA[0])
    user = one(connection, "INSERT INTO users (login,display_name) VALUES ('before-migration','Анна') RETURNING id")
    org = one(connection, "INSERT INTO organizations (slug,name,owner_id) VALUES ('migration-test','Migration',%s) RETURNING id", (user,))
    repo = one(connection, "INSERT INTO repositories (organization_id,slug) VALUES (%s,'test') RETURNING id", (org,))
    for sha, branch in ((BASE, "main"), (TIP_A, "feature")):
        connection.execute("INSERT INTO commits VALUES (%s,%s,%s,'Test',now())", (repo, sha, user))
        connection.execute("INSERT INTO branches VALUES (%s,%s,%s,false)", (repo, branch, sha))
    pull = one(connection, """
        INSERT INTO pull_requests (repository_id,author_id,title,source_branch,target_branch,source_sha,target_sha)
        VALUES (%s,%s,'Upgraded','feature','main',%s,%s) RETURNING id
    """, (repo, user, TIP_A, BASE))
    run_sql(connection, SCHEMA[1])
    assert connection.execute("SELECT title,source_sha,revision FROM pull_requests WHERE id=%s", (pull,)).fetchone() == ("Upgraded", TIP_A, 1)
    for script in (*SCHEMA[2:], "indexes.sql"):
        run_sql(connection, script)


def request(client, method, url, code, token=None, data=None):
    response = client.request(method, url, headers={"Authorization": f"Bearer {token}"} if token else {}, json=data)
    assert response.status_code == code, (method, url, response.status_code, response.text)
    return response.json()


def user(client, login):
    result = request(client, "POST", "/users", 201, data={"login": login, "display_name": login})
    return result["id"], result["token"]


def check_api(client):
    owner_id, owner = user(client, "tester-admin")
    coder_id, coder = user(client, "tester-writer")
    visitor_id, visitor = user(client, "tester-viewer")
    unused_id, unused = user(client, "tester-unused")
    request(client, "GET", "/users/me", 401)
    assert request(client, "GET", "/users/me", 200, owner)["id"] == owner_id
    request(client, "PUT", "/users/me", 200, unused, {"name": "Новое имя"})
    request(client, "DELETE", "/users/me", 200, unused)
    request(client, "GET", "/users/me", 401, unused)

    def call(method, path, status=200, token=owner, data=None):
        return request(client, method, path, status, token, data)

    org = call("POST", "/organizations", 201, data={"slug": "test-space", "name": "Test space"})["id"]
    call("PUT", f"/organizations/{org}", data={"name": "New title"})
    assert call("GET", f"/organizations/{org}")["name"] == "New title"
    for member in (coder_id, visitor_id):
        call("PUT", f"/organizations/{org}/members/{member}")
    repo = call("POST", "/repositories", 201, data={"organization_id": org, "slug": "project"})["id"]
    call("POST", "/repositories", 409, data={"organization_id": org, "slug": "project"})
    junk = call("POST", "/repositories", 201, data={"organization_id": org, "slug": "cleanup"})["id"]
    call("DELETE", f"/repositories/{junk}")
    root = f"/repositories/{repo}"
    call("GET", root, 403, token=visitor)
    call("PUT", root, data={"description": "project description"})
    assert call("GET", root)["description"] == "project description"
    call("PUT", f"{root}/members/{coder_id}", data={"role": "write"})
    call("PUT", f"{root}/members/{visitor_id}", data={"role": "read"})
    call("POST", f"{root}/issues", 403, visitor, {"title": "Forbidden"})
    call("POST", f"{root}/issues", 422, data={"title": " "})
    first = call("POST", f"{root}/issues", 201, coder, {"title": "First"})["id"]
    second = call("POST", f"{root}/issues", 201, coder, {"title": "Second"})["id"]
    call("PUT", f"{root}/issues/{second}", token=coder, data={"title": "Second", "state": "closed"})
    assert call("GET", f"{root}/issues/{second}")["closed_at"]
    assert [row["id"] for row in call("GET", f"{root}/issues?state=open&order=oldest&limit=1&offset=0")] == [first]
    call("DELETE", f"{root}/issues/{second}")
    call("GET", f"{root}/issues/{second}", 404)

    def commit(sha, parents, token=owner, expected=201):
        return call("POST", f"{root}/commits", expected, token,
                    {"sha": sha, "message": "Test commit", "committed_at": STAMP, "parents": parents})

    commit(BASE, [])
    commit(INVALID, ["a" * 40], expected=409)
    assert [c["sha"] for c in call("GET", f"{root}/commits")] == [BASE]
    call("PUT", f"{root}/branch-head?name=main", data={"expected_sha": None, "new_sha": BASE})
    pulls = []
    for name, tip in (("fix-a", TIP_A), ("fix-b", TIP_B)):
        commit(tip, [BASE], coder)
        call("POST", f"{root}/branches", 201, coder, {"name": name, "head_sha": tip})
        p = call("POST", f"{root}/pulls", 201, coder, {"title": name, "source_branch": name})["id"]
        pulls.append(p)
        call("POST", f"/pulls/{p}/reviews", 422, coder, {"revision": 1, "decision": "approved"})
    queue = call("GET", f"{root}/reports/review_queue")
    assert [row["id"] for row in queue] == pulls
    activity = call("GET", f"{root}/reports/developer_activity")
    assert [(row["login"], row["commits"], row["place"]) for row in activity] == [
        ("tester-writer", 2, 1), ("tester-admin", 1, 2), ("tester-viewer", 0, 3)
    ]
    assert [row["login"] for row in call("GET", f"{root}/reports/members_without_commits")] == ["tester-viewer"]
    assert [row["id"] for row in call("GET", f"{root}/reports/open_issues")] == [first]
    for name in REPORTS:
        call("GET", f"{root}/reports/{name}")
    call("POST", f"/pulls/{pulls[0]}/merge", 409)
    for pull in pulls:
        call("POST", f"/pulls/{pull}/reviews", data={"revision": 1, "decision": "approved"})
    return owner_id, owner, coder, repo, pulls


def check_atomicity(database, owner, repo, pull):
    # Ошибка появляется ПОСЛЕ UPDATE branches. Временный тестовый триггер имитирует сбой записи PR.
    with psycopg.connect(dbname=database, autocommit=True) as admin:
        before = one(admin, "SELECT count(*) FROM audit_log")
        admin.execute("""
            CREATE FUNCTION fail_for_test() RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN RAISE EXCEPTION 'Искусственная ошибка в тесте'; END;
            $$;
            CREATE TRIGGER fail_for_test AFTER UPDATE ON pull_requests FOR EACH ROW EXECUTE FUNCTION fail_for_test();
        """)
        try:
            with psycopg.connect(dbname=database) as failed:
                failed.execute("SELECT merge_pull(%s,%s)", (owner, pull))
        except psycopg.errors.RaiseException as exc:
            assert "Искусственная ошибка" in str(exc)
        else:
            raise AssertionError("Ожидался полный откат")
        assert one(admin, "SELECT head_sha FROM branches WHERE repository_id=%s AND name='main'", (repo,)) == BASE
        assert one(admin, "SELECT state FROM pull_requests WHERE id=%s", (pull,)) == "open"
        assert one(admin, "SELECT count(*) FROM audit_log") == before
        admin.execute("DROP TRIGGER fail_for_test ON pull_requests; DROP FUNCTION fail_for_test()")


def check_concurrency(database, owner, repo, pulls):
    # Два независимых подключения. Первое удерживает блокировку main, пока второе не начнёт ждать.
    pids = Queue()

    def second_merge():
        try:
            with psycopg.connect(dbname=database) as second:
                second.execute("SET LOCAL statement_timeout='5s'")
                pids.put(second.info.backend_pid)
                second.execute("SELECT merge_pull(%s,%s)", (owner, pulls[1]))
        except psycopg.errors.RaiseException as exc:
            return str(exc)
        return "unexpected success"

    with ThreadPoolExecutor(1) as pool, psycopg.connect(dbname=database) as first:
        assert one(first, "SELECT merge_pull(%s,%s)", (owner, pulls[0])) == TIP_A
        result = pool.submit(second_merge)
        other_pid = pids.get(timeout=3)
        deadline = monotonic() + 3
        while monotonic() < deadline:
            if one(first, "SELECT %s=ANY(pg_blocking_pids(%s))", (first.info.backend_pid, other_pid)):
                break
            sleep(0.02)
        else:
            raise AssertionError("Второе подключение не ждёт первое")
        first.commit()
        assert "Ветки изменились" in result.result(timeout=3)
        assert one(first, "SELECT head_sha FROM branches WHERE repository_id=%s AND name='main'", (repo,)) == TIP_A
        assert first.execute("SELECT state FROM pull_requests WHERE id=ANY(%s) ORDER BY id", (pulls,)).fetchall() == [("merged",), ("open",)]


def check_unsafe_pattern(database, repo):
    # На одноразовой копии строки показана ошибка алгоритма «прочитал, потом записал без проверки».
    with psycopg.connect(dbname=database) as a, psycopg.connect(dbname=database) as b:
        a.execute("CREATE TABLE unsafe_demo AS SELECT head_sha FROM branches WHERE repository_id=%s AND name='main'", (repo,))
        a.execute("UPDATE unsafe_demo SET head_sha=%s", (BASE,))
        a.commit()
        assert one(a, "SELECT head_sha FROM unsafe_demo") == one(b, "SELECT head_sha FROM unsafe_demo") == BASE
        a.execute("UPDATE unsafe_demo SET head_sha=%s", (TIP_A,))
        a.commit()
        b.execute("UPDATE unsafe_demo SET head_sha=%s", (TIP_B,))
        b.commit()
        assert one(a, "SELECT head_sha FROM unsafe_demo") == TIP_B
        a.execute("DROP TABLE unsafe_demo")


def check_import(database, owner_id, repo):
    with TemporaryDirectory() as directory:
        path = Path(directory) / "issues.csv"
        path.write_text("title,body\nCSV title,ok\n,bad\n", encoding="utf-8")
        try:
            with psycopg.connect(dbname=database) as connection:
                load(connection, path, owner_id, repo)
        except ValueError as exc:
            assert "Строка 3" in str(exc)
        else:
            raise AssertionError("Некорректный CSV должен быть отклонён")
        with psycopg.connect(dbname=database) as connection:
            assert one(connection, "SELECT count(*) FROM issues WHERE title='CSV title'") == 0
            path.write_text("title,body\nCSV title,ok\n", encoding="utf-8")
            assert load(connection, path, owner_id, repo) == 1


def main():
    admin_user = os.environ.get("PGUSER", "postgres")
    admin_password = os.environ.get("PGPASSWORD")
    with temporary_database("test") as db:
        with psycopg.connect(dbname=db, autocommit=True) as migration:
            check_migration(migration)
        os.environ.update(PGDATABASE=db, PGUSER="forge_app", PGPASSWORD=os.environ.get("APP_DB_PASSWORD", ""))
        try:
            with TestClient(app) as client:
                assert client.get("/openapi.json").status_code == 200
                owner_id, owner, coder, repo, pulls = check_api(client)
                with psycopg.connect() as application:
                    try:
                        application.execute("UPDATE branches SET head_sha=NULL")
                    except psycopg.errors.InsufficientPrivilege:
                        application.rollback()
                    else:
                        raise AssertionError("Роль приложения получила прямую запись")
        finally:
            os.environ["PGUSER"] = admin_user
            if admin_password is None:
                os.environ.pop("PGPASSWORD", None)
            else:
                os.environ["PGPASSWORD"] = admin_password
        check_atomicity(db, owner_id, repo, pulls[0])
        check_unsafe_pattern(db, repo)
        check_concurrency(db, owner_id, repo, pulls)
        with psycopg.connect(dbname=db) as connection:
            assert one(connection, "SELECT refresh_pull(%s,%s)", (owner_id, pulls[1])) == 2
            assert one(connection, "SELECT count(*) FROM reviews WHERE pull_id=%s AND revision=1", (pulls[1],)) == 1
            connection.execute("SELECT refresh_project_monthly()")
            assert one(connection, "SELECT coalesce(sum(pulls_merged),0) FROM project_monthly WHERE repository_id=%s", (repo,)) == 1
            seed(connection)
            assert one(connection, "SELECT count(*) FROM issues") >= 1280
            before = one(connection, "SELECT count(*) FROM issues")
            seed(connection)
            assert one(connection, "SELECT count(*) FROM issues") == before
        check_import(db, owner_id, repo)
    print("OK: migration, CRUD, authorization, integrity, reports, audit, rollback, unsafe update, concurrent merge, seed, CSV")


if __name__ == "__main__":
    main()
