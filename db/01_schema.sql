BEGIN;

-- Пользователь работает через приложение. Роль PostgreSQL для приложения определена отдельно.
CREATE TABLE users (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    login text NOT NULL UNIQUE CHECK (login ~ '^[a-z][a-z0-9_-]{2,31}$'),
    display_name text NOT NULL CHECK (length(btrim(display_name)) BETWEEN 1 AND 100)
);

-- Храним только хеш токена. Общий ключ задаёт связь 1:1 с профилем.
CREATE TABLE credentials (
    user_id bigint PRIMARY KEY REFERENCES users ON DELETE CASCADE,
    token_hash text NOT NULL UNIQUE CHECK (token_hash ~ '^[0-9a-f]{64}$')
);

CREATE TABLE organizations (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    slug text NOT NULL UNIQUE CHECK (slug ~ '^[a-z][a-z0-9_-]{2,63}$'),
    name text NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 100),
    owner_id bigint NOT NULL REFERENCES users
);

-- Один человек может состоять в нескольких организациях.
CREATE TABLE organization_members (
    organization_id bigint REFERENCES organizations ON DELETE CASCADE,
    user_id bigint REFERENCES users,
    PRIMARY KEY (organization_id, user_id)
);

CREATE TABLE repositories (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    organization_id bigint NOT NULL REFERENCES organizations,
    slug text NOT NULL CHECK (slug ~ '^[a-z][a-z0-9_-]{2,63}$'),
    description text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (organization_id, slug)
);

CREATE TABLE repository_members (
    repository_id bigint REFERENCES repositories ON DELETE CASCADE,
    user_id bigint REFERENCES users,
    role text NOT NULL CHECK (role IN ('admin', 'write', 'read')),
    PRIMARY KEY (repository_id, user_id)
);

-- Хеш идентифицирует коммит внутри репозитория. Составные FK ниже исключают ссылки между репозиториями.
CREATE TABLE commits (
    repository_id bigint REFERENCES repositories ON DELETE CASCADE,
    sha text CHECK (sha ~ '^[0-9a-f]{40}$'),
    author_id bigint NOT NULL REFERENCES users,
    message text NOT NULL CHECK (length(btrim(message)) BETWEEN 1 AND 300),
    committed_at timestamptz NOT NULL,
    PRIMARY KEY (repository_id, sha)
);

CREATE TABLE commit_parents (
    repository_id bigint,
    child_sha text,
    parent_sha text,
    position smallint NOT NULL CHECK (position IN (1, 2)),
    PRIMARY KEY (repository_id, child_sha, position),
    UNIQUE (repository_id, child_sha, parent_sha),
    FOREIGN KEY (repository_id, child_sha) REFERENCES commits ON DELETE CASCADE,
    FOREIGN KEY (repository_id, parent_sha) REFERENCES commits,
    CHECK (child_sha <> parent_sha)
);

CREATE TABLE branches (
    repository_id bigint REFERENCES repositories ON DELETE CASCADE,
    name text CHECK (name ~ '^[a-zA-Z0-9][a-zA-Z0-9_/-]{0,62}$' AND name !~ '(/$|//)'),
    head_sha text,
    protected boolean NOT NULL DEFAULT false,
    PRIMARY KEY (repository_id, name),
    FOREIGN KEY (repository_id, head_sha) REFERENCES commits
);

CREATE TABLE issues (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    repository_id bigint NOT NULL REFERENCES repositories ON DELETE CASCADE,
    author_id bigint NOT NULL REFERENCES users,
    title text NOT NULL CHECK (length(btrim(title)) BETWEEN 1 AND 160),
    body text NOT NULL DEFAULT '',
    state text NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'closed')),
    created_at timestamptz NOT NULL DEFAULT now(),
    closed_at timestamptz,
    CHECK ((state = 'closed') = (closed_at IS NOT NULL)),
    CHECK (closed_at >= created_at)
);

CREATE TABLE pull_requests (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    repository_id bigint NOT NULL REFERENCES repositories ON DELETE CASCADE,
    author_id bigint NOT NULL REFERENCES users,
    title text NOT NULL CHECK (length(btrim(title)) BETWEEN 1 AND 160),
    source_branch text NOT NULL,
    target_branch text NOT NULL,
    source_sha text NOT NULL,
    target_sha text NOT NULL,
    state text NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'merged', 'closed')),
    created_at timestamptz NOT NULL DEFAULT now(),
    merged_at timestamptz,
    FOREIGN KEY (repository_id, source_branch) REFERENCES branches,
    FOREIGN KEY (repository_id, target_branch) REFERENCES branches,
    FOREIGN KEY (repository_id, source_sha) REFERENCES commits,
    FOREIGN KEY (repository_id, target_sha) REFERENCES commits,
    CHECK (source_branch <> target_branch AND source_sha <> target_sha),
    CHECK ((state = 'merged') = (merged_at IS NOT NULL)),
    CHECK (merged_at >= created_at)
);

-- Старая проверка хранится в истории, но действует только для той версии PR, которую проверили.
CREATE TABLE reviews (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    pull_id bigint NOT NULL REFERENCES pull_requests ON DELETE CASCADE,
    reviewer_id bigint NOT NULL REFERENCES users,
    revision integer NOT NULL CHECK (revision > 0),
    decision text NOT NULL CHECK (decision IN ('approved', 'changes_requested')),
    body text NOT NULL DEFAULT '',
    reviewed_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (pull_id, reviewer_id, revision)
);

-- Журнал переживает удаление исходной строки. JSONB хранит снимки до и после изменения.
CREATE TABLE audit_log (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    entity text NOT NULL,
    operation text NOT NULL,
    changed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    actor_id bigint,
    old_row jsonb,
    new_row jsonb
);
COMMIT;
