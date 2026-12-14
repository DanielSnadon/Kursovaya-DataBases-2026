-- Частичный индекс хранит только открытые задачи, которых в истории мало.
CREATE INDEX issues_open_queue ON issues (repository_id, created_at DESC, id DESC) WHERE state = 'open';

-- Два условия равенства фиксируют проект и автора, затем индекс отдаёт последние задачи в нужном порядке.
CREATE INDEX issues_by_author ON issues (repository_id, author_id, created_at DESC, id DESC);

-- Для закрытых задач считаем строки на коротком отрезке по времени закрытия.
CREATE INDEX issues_closed_period ON issues (repository_id, closed_at) WHERE state = 'closed';
