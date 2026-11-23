BEGIN;

-- Функции записи работают с правами владельца. Имена объектов разрешаются только в контролируемой схеме.
CREATE FUNCTION require_repo(p_user bigint, p_repo bigint, p_level text)
RETURNS void LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE
    member_role text;
BEGIN
    SELECT role INTO member_role FROM repository_members
    WHERE repository_id = p_repo AND user_id = p_user FOR SHARE;
    IF member_role IS NULL OR (p_level = 'admin' AND member_role <> 'admin')
       OR (p_level = 'write' AND member_role = 'read') THEN
        RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'Недостаточно прав в репозитории';
    END IF;
END;
$$;

CREATE FUNCTION register_user(p_login text, p_name text, p_token text)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE new_id bigint;
BEGIN
    INSERT INTO users (login, display_name) VALUES (p_login, p_name) RETURNING id INTO new_id;
    INSERT INTO credentials VALUES (new_id, p_token);
    RETURN new_id;
END;
$$;

CREATE FUNCTION authenticate(p_hash text)
RETURNS bigint LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
    SELECT user_id FROM credentials WHERE token_hash = p_hash
$$;

-- Профиль можно закрыть, пока он не нужен для истории проектов.
CREATE FUNCTION change_user(p_actor bigint, p_name text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF p_name IS NULL THEN DELETE FROM users WHERE id = p_actor;
    ELSE UPDATE users SET display_name = p_name WHERE id = p_actor;
    END IF;
END;
$$;

CREATE FUNCTION create_organization(p_actor bigint, p_slug text, p_name text)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE new_id bigint;
BEGIN
    INSERT INTO organizations (slug, name, owner_id)
    VALUES (p_slug, p_name, p_actor) RETURNING id INTO new_id;
    INSERT INTO organization_members VALUES (new_id, p_actor);
    RETURN new_id;
END;
$$;

CREATE FUNCTION change_organization(p_actor bigint, p_org bigint, p_name text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    PERFORM 1 FROM organizations WHERE id = p_org AND owner_id = p_actor FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'Требуются права владельца организации'; END IF;
    IF p_name IS NULL THEN DELETE FROM organizations WHERE id = p_org;
    ELSE UPDATE organizations SET name = p_name WHERE id = p_org;
    END IF;
END;
$$;

CREATE FUNCTION add_org_member(p_actor bigint, p_org bigint, p_user bigint)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    PERFORM 1 FROM organizations WHERE id = p_org AND owner_id = p_actor FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'Требуются права владельца организации'; END IF;
    INSERT INTO organization_members VALUES (p_org, p_user) ON CONFLICT DO NOTHING;
END;
$$;

-- Один вызов создаёт репозиторий, права и защищённую main. Ошибка в любом шаге откатывает все три записи.
CREATE FUNCTION create_repository(p_actor bigint, p_org bigint, p_slug text, p_description text)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE new_id bigint;
BEGIN
    PERFORM 1 FROM organization_members WHERE organization_id = p_org AND user_id = p_actor FOR SHARE;
    IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'Требуется членство в организации'; END IF;
    INSERT INTO repositories (organization_id, slug, description)
    VALUES (p_org, p_slug, p_description) RETURNING id INTO new_id;
    INSERT INTO repository_members VALUES (new_id, p_actor, 'admin');
    INSERT INTO branches VALUES (new_id, 'main', NULL, true);
    RETURN new_id;
END;
$$;

CREATE FUNCTION set_repo_member(p_actor bigint, p_repo bigint, p_user bigint, p_role text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    PERFORM require_repo(p_actor, p_repo, 'admin');
    IF p_actor = p_user THEN RAISE EXCEPTION USING ERRCODE = 'P0001', MESSAGE = 'Собственную роль менять нельзя'; END IF;
    PERFORM 1 FROM repositories r JOIN organization_members m ON m.organization_id = r.organization_id
    WHERE r.id = p_repo AND m.user_id = p_user FOR SHARE OF m;
    IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'Пригласите пользователя в организацию'; END IF;
    IF p_role IS NULL THEN
        DELETE FROM repository_members WHERE repository_id = p_repo AND user_id = p_user;
    ELSE
        INSERT INTO repository_members VALUES (p_repo, p_user, p_role)
        ON CONFLICT (repository_id, user_id) DO UPDATE SET role = EXCLUDED.role;
    END IF;
END;
$$;

CREATE FUNCTION change_repository(p_actor bigint, p_repo bigint, p_description text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    PERFORM require_repo(p_actor, p_repo, 'admin');
    IF p_description IS NULL THEN DELETE FROM repositories WHERE id = p_repo;
    ELSE UPDATE repositories SET description = p_description WHERE id = p_repo;
    END IF;
END;
$$;

-- Импорт принимает метаданные от Git. Сначала импортируют родителей, затем потомков.
-- Новое ребро всегда ссылается на ранее существовавший коммит, поэтому цикл появиться не может.
CREATE FUNCTION import_commit(p_actor bigint, p_repo bigint, p_sha text, p_message text,
                              p_time timestamptz, p_parents text[])
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    PERFORM require_repo(p_actor, p_repo, 'write');
    IF cardinality(p_parents) > 2 OR p_sha = ANY(p_parents) THEN
        RAISE EXCEPTION USING ERRCODE = 'P0001', MESSAGE = 'Недопустимый список родителей';
    END IF;
    INSERT INTO commits VALUES (p_repo, p_sha, p_actor, p_message, p_time);
    INSERT INTO commit_parents (repository_id, child_sha, parent_sha, position)
    SELECT p_repo, p_sha, parent, position::smallint
    FROM unnest(p_parents) WITH ORDINALITY AS rows(parent, position);
END;
$$;

-- Идём от нового коммита к его родителям. UNION убирает повторные вершины графа.
CREATE FUNCTION descends_from(p_repo bigint, p_tip text, p_base text)
RETURNS boolean LANGUAGE sql STABLE SET search_path = pg_catalog, public, pg_temp AS $$
    WITH RECURSIVE ancestors(sha) AS (
        SELECT p_tip
        UNION
        SELECT cp.parent_sha FROM commit_parents cp JOIN ancestors a ON a.sha = cp.child_sha
        WHERE cp.repository_id = p_repo
    )
    SELECT EXISTS (SELECT 1 FROM ancestors WHERE sha = p_base)
$$;

CREATE FUNCTION create_branch(p_actor bigint, p_repo bigint, p_name text, p_head text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    PERFORM require_repo(p_actor, p_repo, 'write');
    INSERT INTO branches VALUES (p_repo, p_name, p_head, false);
END;
$$;

CREATE FUNCTION advance_branch(p_actor bigint, p_repo bigint, p_name text, p_expected text, p_new text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE current_branch branches%ROWTYPE;
BEGIN
    PERFORM require_repo(p_actor, p_repo, 'write');
    SELECT * INTO current_branch FROM branches WHERE repository_id = p_repo AND name = p_name FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = 'P0002', MESSAGE = 'Ветка не найдена'; END IF;
    IF current_branch.head_sha IS DISTINCT FROM p_expected THEN
        RAISE EXCEPTION USING ERRCODE = 'P0001', MESSAGE = 'Ветка уже обновилась';
    END IF;
    IF current_branch.protected THEN
        -- Пустая main инициализируется администратором одним корневым коммитом.
        PERFORM require_repo(p_actor, p_repo, 'admin');
        IF current_branch.head_sha IS NOT NULL OR EXISTS (
            SELECT 1 FROM commit_parents WHERE repository_id = p_repo AND child_sha = p_new
        ) THEN RAISE EXCEPTION USING ERRCODE = 'P0001', MESSAGE = 'Для изменения main нужен PR'; END IF;
    ELSIF current_branch.head_sha IS NOT NULL AND NOT descends_from(p_repo, p_new, current_branch.head_sha) THEN
        RAISE EXCEPTION USING ERRCODE = 'P0001', MESSAGE = 'Обновление должно сохранять историю ветки';
    END IF;
    IF p_new IS NULL THEN RAISE EXCEPTION USING ERRCODE = '23502', MESSAGE = 'Укажите новый коммит'; END IF;
    UPDATE branches SET head_sha = p_new WHERE repository_id = p_repo AND name = p_name;
END;
$$;

CREATE FUNCTION open_pull(p_actor bigint, p_repo bigint, p_title text, p_source text, p_target text)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE new_id bigint;
BEGIN
    PERFORM require_repo(p_actor, p_repo, 'write');
    -- Оба указателя читаются одним оператором и относятся к одному снимку данных.
    INSERT INTO pull_requests (repository_id, author_id, title, source_branch, target_branch, source_sha, target_sha)
    SELECT p_repo, p_actor, p_title, s.name, t.name, s.head_sha, t.head_sha
    FROM branches s JOIN branches t USING (repository_id)
    WHERE s.repository_id = p_repo AND s.name = p_source AND t.name = p_target
    RETURNING id INTO new_id;
    IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = 'P0002', MESSAGE = 'Ветка не найдена'; END IF;
    RETURN new_id;
END;
$$;

CREATE FUNCTION refresh_pull(p_actor bigint, p_pull bigint)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE pr pull_requests%ROWTYPE;
DECLARE new_source text;
DECLARE new_target text;
BEGIN
    SELECT * INTO pr FROM pull_requests WHERE id = p_pull FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = 'P0002', MESSAGE = 'PR не найден'; END IF;
    PERFORM require_repo(p_actor, pr.repository_id, 'write');
    IF pr.state <> 'open' THEN RAISE EXCEPTION USING ERRCODE = 'P0001', MESSAGE = 'PR уже закрыт'; END IF;
    SELECT s.head_sha, t.head_sha INTO new_source, new_target
    FROM branches s JOIN branches t USING (repository_id)
    WHERE s.repository_id = pr.repository_id AND s.name = pr.source_branch AND t.name = pr.target_branch;
    IF (new_source, new_target) IS DISTINCT FROM (pr.source_sha, pr.target_sha) THEN
        UPDATE pull_requests SET source_sha = new_source, target_sha = new_target, revision = revision + 1
        WHERE id = p_pull RETURNING revision INTO pr.revision;
    END IF;
    RETURN pr.revision;
END;
$$;

CREATE FUNCTION close_pull(p_actor bigint, p_pull bigint)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE pr pull_requests%ROWTYPE;
BEGIN
    SELECT * INTO pr FROM pull_requests WHERE id = p_pull FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = 'P0002', MESSAGE = 'PR не найден'; END IF;
    PERFORM require_repo(p_actor, pr.repository_id, 'write');
    IF pr.state <> 'open' THEN RAISE EXCEPTION USING ERRCODE = 'P0001', MESSAGE = 'PR уже закрыт'; END IF;
    UPDATE pull_requests SET state = 'closed' WHERE id = p_pull;
END;
$$;

-- Правило работает и при прямом INSERT, например в скрипте загрузки данных.
CREATE FUNCTION validate_review()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE pr pull_requests%ROWTYPE;
BEGIN
    SELECT * INTO pr FROM pull_requests WHERE id = NEW.pull_id FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = '23503', MESSAGE = 'PR не найден'; END IF;
    IF NEW.reviewer_id = pr.author_id OR pr.state <> 'open' OR NEW.revision <> pr.revision THEN
        RAISE EXCEPTION USING ERRCODE = '23514', MESSAGE = 'Ревью требует открытого PR, текущей версии и другого автора';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER validate_review_before_write BEFORE INSERT OR UPDATE ON reviews
FOR EACH ROW EXECUTE FUNCTION validate_review();

CREATE FUNCTION submit_review(p_actor bigint, p_pull bigint, p_revision integer, p_decision text, p_body text)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE repo_id bigint;
DECLARE review_id bigint;
BEGIN
    SELECT repository_id INTO repo_id FROM pull_requests WHERE id = p_pull FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = 'P0002', MESSAGE = 'PR не найден'; END IF;
    PERFORM require_repo(p_actor, repo_id, 'write');
    INSERT INTO reviews (pull_id, reviewer_id, revision, decision, body)
    VALUES (p_pull, p_actor, p_revision, p_decision, p_body)
    ON CONFLICT (pull_id, reviewer_id, revision) DO UPDATE
    SET decision = EXCLUDED.decision, body = EXCLUDED.body, reviewed_at = now()
    RETURNING id INTO review_id;
    RETURN review_id;
END;
$$;

CREATE FUNCTION merge_pull(p_actor bigint, p_pull bigint)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE pr pull_requests%ROWTYPE;
DECLARE source_now text;
DECLARE target_now text;
BEGIN
    -- Сериализуем решения по одному PR. Затем блокируем обе ветки в едином порядке.
    SELECT * INTO pr FROM pull_requests WHERE id = p_pull FOR UPDATE;
    IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = 'P0002', MESSAGE = 'PR не найден'; END IF;
    PERFORM require_repo(p_actor, pr.repository_id, 'admin');
    IF pr.state <> 'open' THEN RAISE EXCEPTION USING ERRCODE = 'P0001', MESSAGE = 'PR уже закрыт'; END IF;
    PERFORM 1 FROM branches WHERE repository_id = pr.repository_id AND name IN (pr.source_branch, pr.target_branch)
    ORDER BY name FOR UPDATE;
    SELECT head_sha INTO source_now FROM branches WHERE repository_id = pr.repository_id AND name = pr.source_branch;
    SELECT head_sha INTO target_now FROM branches WHERE repository_id = pr.repository_id AND name = pr.target_branch;
    IF (source_now, target_now) IS DISTINCT FROM (pr.source_sha, pr.target_sha) THEN
        RAISE EXCEPTION USING ERRCODE = 'P0001', MESSAGE = 'Ветки изменились. Обновите PR и запросите новое ревью';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM reviews rv JOIN repository_members m ON m.repository_id = pr.repository_id AND m.user_id = rv.reviewer_id
        WHERE rv.pull_id = p_pull AND rv.revision = pr.revision AND rv.decision = 'approved'
          AND m.role IN ('write', 'admin') FOR SHARE OF m
    ) OR EXISTS (
        SELECT 1 FROM reviews rv JOIN repository_members m ON m.repository_id = pr.repository_id AND m.user_id = rv.reviewer_id
        WHERE rv.pull_id = p_pull AND rv.revision = pr.revision AND rv.decision = 'changes_requested'
          AND m.role IN ('write', 'admin') FOR SHARE OF m
    ) THEN RAISE EXCEPTION USING ERRCODE = 'P0001', MESSAGE = 'Требуется одобрение и отсутствие запросов на исправления'; END IF;
    IF NOT descends_from(pr.repository_id, source_now, target_now) THEN
        RAISE EXCEPTION USING ERRCODE = 'P0001', MESSAGE = 'Подготовьте объединение локально и импортируйте обновлённую ветку';
    END IF;
    -- При fast-forward переносим указатель на потомка текущего коммита.
    -- Изменение ветки, статус PR и записи аудита фиксируются одним COMMIT приложения.
    UPDATE branches SET head_sha = source_now WHERE repository_id = pr.repository_id AND name = pr.target_branch;
    UPDATE pull_requests SET state = 'merged', merged_at = clock_timestamp() WHERE id = p_pull;
    RETURN source_now;
END;
$$;

CREATE FUNCTION stamp_issue()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    IF NEW.state = 'open' THEN NEW.closed_at := NULL;
    ELSIF OLD.state = 'open' THEN NEW.closed_at := clock_timestamp();
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER stamp_issue_before_change BEFORE UPDATE OF state ON issues
FOR EACH ROW EXECUTE FUNCTION stamp_issue();

CREATE FUNCTION write_issue(p_actor bigint, p_repo bigint, p_issue bigint, p_title text, p_body text, p_state text)
RETURNS bigint LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, public, pg_temp AS $$
DECLARE result_id bigint;
BEGIN
    PERFORM require_repo(p_actor, p_repo, 'write');
    IF p_issue IS NULL THEN
        INSERT INTO issues (repository_id, author_id, title, body)
        VALUES (p_repo, p_actor, p_title, p_body) RETURNING id INTO result_id;
    ELSIF p_title IS NULL THEN
        PERFORM require_repo(p_actor, p_repo, 'admin');
        DELETE FROM issues WHERE id = p_issue AND repository_id = p_repo RETURNING id INTO result_id;
    ELSE
        UPDATE issues SET title = p_title, body = p_body, state = p_state
        WHERE id = p_issue AND repository_id = p_repo RETURNING id INTO result_id;
    END IF;
    IF result_id IS NULL THEN RAISE EXCEPTION USING ERRCODE = 'P0002', MESSAGE = 'Задача не найдена'; END IF;
    RETURN result_id;
END;
$$;

CREATE FUNCTION audit_changes()
RETURNS trigger LANGUAGE plpgsql SET search_path = pg_catalog, public, pg_temp AS $$
BEGIN
    INSERT INTO audit_log (entity, operation, actor_id, old_row, new_row)
    VALUES (TG_TABLE_NAME, TG_OP, nullif(current_setting('app.actor_id', true), '')::bigint,
            CASE WHEN TG_OP <> 'INSERT' THEN to_jsonb(OLD) END,
            CASE WHEN TG_OP <> 'DELETE' THEN to_jsonb(NEW) END);
    RETURN NULL;
END;
$$;

CREATE TRIGGER audit_issue AFTER INSERT OR UPDATE OR DELETE ON issues
FOR EACH ROW EXECUTE FUNCTION audit_changes();
CREATE TRIGGER audit_pull AFTER INSERT OR UPDATE OR DELETE ON pull_requests
FOR EACH ROW EXECUTE FUNCTION audit_changes();
CREATE TRIGGER audit_branch AFTER INSERT OR UPDATE OR DELETE ON branches
FOR EACH ROW EXECUTE FUNCTION audit_changes();

COMMIT;
