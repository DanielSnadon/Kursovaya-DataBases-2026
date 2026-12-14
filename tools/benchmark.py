import argparse
import csv
import json
from pathlib import Path
from statistics import median

import psycopg

from tools.common import SCHEMA, run_sql, temporary_database


QUERIES = {
    "open_queue": """
        SELECT id,title FROM issues WHERE repository_id=%s AND state='open'
        ORDER BY created_at DESC,id DESC LIMIT 25
    """,
    "author_history": """
        SELECT id,title FROM issues WHERE repository_id=%s AND author_id=%s
        ORDER BY created_at DESC,id DESC LIMIT 25
    """,
    "closed_period": """
        SELECT count(*) FROM issues WHERE repository_id=%s AND state='closed'
        AND closed_at >= timestamptz '2025-12-01 00:00+00'
        AND closed_at < timestamptz '2025-12-08 00:00+00'
    """,
}


def fill(connection, volume):
    # 40 проектов, 120 авторов, год истории. Открыта примерно каждая сотая задача.
    connection.execute("""
        INSERT INTO users (login,display_name)
        SELECT 'bench-'||g, 'Developer '||g FROM generate_series(1,120) g;
        INSERT INTO organizations (slug,name,owner_id) VALUES ('bench-org','Benchmark',1);
        INSERT INTO repositories (organization_id,slug)
        SELECT 1, 'project-'||g FROM generate_series(1,40) g
    """)
    connection.execute("""
        INSERT INTO issues (repository_id,author_id,title,state,created_at,closed_at)
        SELECT 1+i%%40, 1+(i/40)%%120, 'Maintenance issue '||i,
               CASE WHEN (i/40)%%101=0 THEN 'open' ELSE 'closed' END,
               started, CASE WHEN (i/40)%%101<>0 THEN started+interval '1 day' END
        FROM generate_series(1,%s) i
        CROSS JOIN LATERAL (
            SELECT timestamptz '2025-01-01 08:00+00' + ((i*11)%%365) * interval '1 day' AS started
        ) d
    """, (volume,))
    connection.execute("VACUUM (ANALYZE) issues")


def measure(connection, result_dir, stage):
    results = {}
    parameters = {"open_queue": (7,), "author_history": (7, 18), "closed_period": (7,)}
    for name, query in QUERIES.items():
        # Прогрев и пять замеров на одинаковых данных. Полные планы остаются в JSON.
        connection.execute(query, parameters[name]).fetchall()
        plans = [
            connection.execute("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) " + query, parameters[name]).fetchone()[0][0]
            for _ in range(5)
        ]
        (result_dir / f"{name}_{stage}.json").write_text(json.dumps(plans, indent=2), encoding="utf-8")
        root = plans[0]["Plan"]
        nodes = [root]
        scans = []
        while nodes:
            node = nodes.pop()
            if "Scan" in node["Node Type"]:
                scans.append(node.get("Index Name", node["Node Type"]))
            nodes.extend(node.get("Plans", []))
        results[name] = (
            median(p["Execution Time"] for p in plans),
            root.get("Shared Hit Blocks", 0) + root.get("Shared Read Blocks", 0),
            " / ".join(scans),
        )
    return results


def benchmark(volume, out):
    out.mkdir(parents=True, exist_ok=True)
    with temporary_database("bench") as database, psycopg.connect(dbname=database, autocommit=True) as connection:
        for script in SCHEMA:
            run_sql(connection, script)
        fill(connection, volume)
        before = measure(connection, out, "before")
        run_sql(connection, "indexes.sql")
        after = measure(connection, out, "after")
        version = connection.execute("SHOW server_version").fetchone()[0]
    with (out / "comparison.csv").open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(["query", "rows", "postgres", "before_ms", "after_ms", "before_blocks", "after_blocks", "before_scan", "after_scan"])
        for name in QUERIES:
            old_ms, old_blocks, old_scan = before[name]
            new_ms, new_blocks, new_scan = after[name]
            writer.writerow([name, volume, version, old_ms, new_ms, old_blocks, new_blocks, old_scan, new_scan])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Сравнить планы и медианы EXPLAIN ANALYZE")
    parser.add_argument("--rows", type=int, default=120000)
    parser.add_argument("--out", type=Path, default=Path("results"))
    args = parser.parse_args()
    if not 100000 <= args.rows <= 2_000_000:
        parser.error("--rows должен быть в диапазоне от 100000 до 2000000")
    benchmark(args.rows, args.out)
    print(args.out / "comparison.csv")
