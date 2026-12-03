CREATE INDEX issues_open_queue ON issues (repository_id, created_at DESC, id DESC) WHERE state = 'open';

CREATE INDEX issues_by_author ON issues (repository_id, author_id, created_at DESC, id DESC);

CREATE INDEX issues_closed_period ON issues (repository_id, closed_at) WHERE state = 'closed';
