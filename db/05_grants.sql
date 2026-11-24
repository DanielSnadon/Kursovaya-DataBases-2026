BEGIN;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE EXECUTE ON ALL FUNCTIONS IN SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO forge_app;
-- Учётная запись приложения читает только данные, нужные для API. Аудит и токены ей недоступны.
GRANT SELECT ON users, organizations, organization_members, repositories, repository_members,
    branches, commits, commit_parents, issues, pull_requests, reviews,
    issue_details, pull_overview, project_monthly TO forge_app;
GRANT EXECUTE ON FUNCTION
    register_user(text,text,text), authenticate(text), create_organization(bigint,text,text),
    change_user(bigint,text), change_organization(bigint,bigint,text), add_org_member(bigint,bigint,bigint), create_repository(bigint,bigint,text,text),
    set_repo_member(bigint,bigint,bigint,text), change_repository(bigint,bigint,text),
    import_commit(bigint,bigint,text,text,timestamptz,text[]), create_branch(bigint,bigint,text,text),
    advance_branch(bigint,bigint,text,text,text), open_pull(bigint,bigint,text,text,text),
    refresh_pull(bigint,bigint), close_pull(bigint,bigint), submit_review(bigint,bigint,integer,text,text),
    merge_pull(bigint,bigint), write_issue(bigint,bigint,bigint,text,text,text)
TO forge_app;
COMMIT;
