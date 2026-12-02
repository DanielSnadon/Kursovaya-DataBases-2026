BEGIN;

-- VIEW выполняет запрос заново при каждом чтении. Список задач сразу видит изменения.
CREATE VIEW issue_details AS
SELECT i.*, u.login AS author_login, r.slug AS repository_slug
FROM issues i JOIN users u ON u.id = i.author_id JOIN repositories r ON r.id = i.repository_id;

-- LEFT JOIN оставляет PR даже там, где ещё никто не оставил ревью.
CREATE VIEW pull_overview AS
SELECT p.id, p.repository_id, p.title, p.author_id, u.login AS author_login,
       p.state, p.source_branch, p.target_branch, p.source_sha, p.target_sha, p.revision,
       p.created_at, p.merged_at, min(rv.reviewed_at) AS first_review_at
FROM pull_requests p JOIN users u ON u.id = p.author_id
LEFT JOIN reviews rv ON rv.pull_id = p.id
GROUP BY p.id, u.login;

-- Материализованное представление хранит готовые месячные суммы. Часовой пояс отчётности — UTC.
CREATE MATERIALIZED VIEW project_monthly AS
WITH events AS (
    SELECT repository_id, created_at AS event_at, 'issue' AS kind FROM issues
    UNION ALL SELECT repository_id, created_at, 'opened' FROM pull_requests
    UNION ALL SELECT repository_id, merged_at, 'merged' FROM pull_requests WHERE state = 'merged'
    UNION ALL SELECT repository_id, committed_at, 'commit' FROM commits
)
SELECT repository_id, date_trunc('month', event_at AT TIME ZONE 'UTC')::date AS month,
       count(*) FILTER (WHERE kind = 'issue') AS issues_opened,
       count(*) FILTER (WHERE kind = 'opened') AS pulls_opened,
       count(*) FILTER (WHERE kind = 'merged') AS pulls_merged,
       count(*) FILTER (WHERE kind = 'commit') AS commits_added
FROM events GROUP BY repository_id, month;

CREATE UNIQUE INDEX project_monthly_key ON project_monthly (repository_id, month);

CREATE FUNCTION refresh_project_monthly()
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    REFRESH MATERIALIZED VIEW CONCURRENTLY project_monthly;
END;
$$;

COMMIT;
