REPORTS = {

    "open_issues": """
        SELECT id, title, author_login, repository_slug, created_at FROM issue_details
        WHERE repository_id = %(repo)s AND state = 'open'
        ORDER BY created_at DESC, id DESC LIMIT 50
    """,

    "review_queue": """
        SELECT p.id, p.title, p.author_login, p.first_review_at FROM pull_overview p
        WHERE p.repository_id = %(repo)s AND p.state = 'open'
          AND EXISTS (SELECT 1 FROM branches b WHERE b.repository_id = p.repository_id
                      AND b.name = p.target_branch AND b.protected)
          AND NOT EXISTS (SELECT 1 FROM reviews rv WHERE rv.pull_id = p.id AND rv.revision = p.revision)
        ORDER BY p.created_at, p.id LIMIT 50
    """,

    "issue_throughput": """
        SELECT author_login, count(*) AS closed_count,
               round(avg(extract(epoch FROM closed_at - created_at) / 3600), 2) AS mean_hours
        FROM issue_details WHERE repository_id = %(repo)s AND state = 'closed'
        GROUP BY author_id, author_login HAVING count(*) >= 2
        ORDER BY closed_count DESC, author_login
    """,

    "monthly_activity": """
        SELECT month, issues_opened, pulls_opened, pulls_merged, commits_added,
               commits_added - lag(commits_added) OVER (ORDER BY month) AS commit_delta
        FROM project_monthly WHERE repository_id = %(repo)s ORDER BY month
    """,

    "commit_share": """
        WITH counts AS (
            SELECT c.sha, c.author_id, c.committed_at,
                   date_trunc('month', c.committed_at AT TIME ZONE 'UTC')::date AS month,
                   count(*) OVER (PARTITION BY c.author_id, date_trunc('month', c.committed_at AT TIME ZONE 'UTC')) AS author_count,
                   count(*) OVER (PARTITION BY date_trunc('month', c.committed_at AT TIME ZONE 'UTC')) AS month_count
            FROM commits c WHERE c.repository_id = %(repo)s
        )
        SELECT c.sha, u.login, c.month, c.author_count, c.month_count,
               round(c.author_count::numeric / c.month_count, 4) AS author_share
        FROM counts c JOIN users u ON u.id = c.author_id ORDER BY c.committed_at DESC, c.sha LIMIT 50
    """,

    "members_without_commits": """
        SELECT u.login, m.role FROM repository_members m JOIN users u ON u.id = m.user_id
        WHERE m.repository_id = %(repo)s AND NOT EXISTS (
            SELECT 1 FROM commits c WHERE c.repository_id = m.repository_id AND c.author_id = m.user_id
        )
        ORDER BY u.login
    """,

    "review_latency": """
        WITH cohorts AS (
            SELECT date_trunc('month', created_at AT TIME ZONE 'UTC')::date AS month, state,
                   extract(epoch FROM first_review_at - created_at) / 3600 AS hours
            FROM pull_overview WHERE repository_id = %(repo)s
        ), monthly AS (
            SELECT month, count(*) AS opened, count(hours) AS reviewed,
                   count(*) FILTER (WHERE state = 'merged') AS merged,
                   round(avg(hours), 2) AS mean_hours FROM cohorts GROUP BY month
        )
        SELECT *, round(merged::numeric / opened, 4) AS merge_share,
               mean_hours - lag(mean_hours) OVER (ORDER BY month) AS hours_delta
        FROM monthly ORDER BY month
    """,

    "developer_activity": """
        WITH changes AS (
            SELECT author_id AS user_id, count(*) AS commits
            FROM commits WHERE repository_id = %(repo)s GROUP BY author_id
        ), deliveries AS (
            SELECT author_id AS user_id, count(*) FILTER (WHERE state = 'merged') AS merged
            FROM pull_requests WHERE repository_id = %(repo)s GROUP BY author_id
        ), checks AS (
            SELECT rv.reviewer_id AS user_id, count(*) AS reviews
            FROM reviews rv JOIN pull_requests p ON p.id = rv.pull_id
            WHERE p.repository_id = %(repo)s GROUP BY rv.reviewer_id
        ), activity AS (
            SELECT u.login, coalesce(c.commits, 0) AS commits,
                   coalesce(d.merged, 0) AS merged, coalesce(k.reviews, 0) AS reviews
            FROM repository_members m JOIN users u ON u.id = m.user_id
            LEFT JOIN changes c ON c.user_id = m.user_id
            LEFT JOIN deliveries d ON d.user_id = m.user_id
            LEFT JOIN checks k ON k.user_id = m.user_id
            WHERE m.repository_id = %(repo)s
        )
        SELECT *, dense_rank() OVER (ORDER BY merged DESC, reviews DESC, commits DESC) AS place
        FROM activity ORDER BY place, login
    """,
}
