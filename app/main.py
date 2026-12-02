import hashlib
import secrets
from typing import Annotated, Literal

import psycopg
from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from psycopg.rows import dict_row
from pydantic import AwareDatetime, BaseModel, Field, StringConstraints

from app.reports import REPORTS


app = FastAPI(title="Repository Collaboration API", version="1.0")
bearer = HTTPBearer(auto_error=False)
Slug = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{2,63}$")]
Login = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{2,31}$")]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Title = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)]
Sha = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{40}$")]
Branch = Annotated[str, StringConstraints(min_length=1, max_length=63)]
Role = Literal["admin", "write", "read"]


class Registration(BaseModel):
    login: Login
    display_name: Name


class NameInput(BaseModel):
    name: Name


class OrganizationInput(BaseModel):
    slug: Slug
    name: Name


class DescriptionInput(BaseModel):
    description: str = Field(default="", max_length=2000)


class RepositoryInput(DescriptionInput):
    organization_id: int = Field(gt=0)
    slug: Slug


class MemberInput(BaseModel):
    role: Role


class CommitInput(BaseModel):
    sha: Sha
    message: str = Field(min_length=1, max_length=300)
    committed_at: AwareDatetime
    parents: list[Sha] = Field(default_factory=list, max_length=2)


class BranchInput(BaseModel):
    name: Branch
    head_sha: Sha


class AdvanceInput(BaseModel):
    expected_sha: Sha | None
    new_sha: Sha


class IssueInput(BaseModel):
    title: Title
    body: str = Field(default="", max_length=5000)


class IssueChange(IssueInput):
    state: Literal["open", "closed"]


class PullInput(BaseModel):
    title: Title
    source_branch: Branch
    target_branch: Branch = "main"


class ReviewInput(BaseModel):
    revision: int = Field(ge=1)
    decision: Literal["approved", "changes_requested"]
    body: str = Field(default="", max_length=5000)


class Page(BaseModel):
    limit: int = Field(default=20, ge=1, le=100)
    offset: int = Field(default=0, ge=0)
    order: Literal["newest", "oldest"] = "newest"


class IssuePage(Page):
    state: Literal["open", "closed"] | None = None


class PullPage(Page):
    state: Literal["open", "closed", "merged"] | None = None


def database(request: Request):
    # Нормальный выход из with делает COMMIT. Исключение из маршрута приводит к ROLLBACK.
    with psycopg.connect(row_factory=dict_row) as connection:
        # На GET права и данные читаются на одном снимке, даже если доступ меняется параллельно.
        if request.method == "GET":
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        yield connection


Connection = Annotated[psycopg.Connection, Depends(database, scope="function")]


def value(connection, query, parameters=()):
    row = connection.execute(query, parameters).fetchone()
    return next(iter(row.values()))


def token_digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def current_user(
    connection: Connection,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
):
    # Клиент предъявляет токен. Подстановка чужого числового ID в JSON не меняет личность.
    user_id = value(connection, "SELECT authenticate(%s)", (token_digest(credentials.credentials),)) if credentials else None
    if user_id is None:
        raise HTTPException(401, "Требуется действующий Bearer-токен", headers={"WWW-Authenticate": "Bearer"})
    connection.execute("SELECT set_config('app.actor_id', %s, true)", (str(user_id),))
    return user_id


Actor = Annotated[int, Depends(current_user)]


def read_access(connection, actor, repo):
    if not value(connection, "SELECT EXISTS (SELECT 1 FROM repository_members WHERE repository_id=%s AND user_id=%s)", (repo, actor)):
        raise HTTPException(403, "Недостаточно прав в репозитории")


def found(row):
    if row is None:
        raise HTTPException(404, "Запись не найдена")
    return row


@app.exception_handler(psycopg.Error)
async def database_error(request, exc):
    # Отдаём понятные ошибки бизнес-функций и общие формулировки для ограничений.
    # Внутренние SQL-запросы и данные из диагностических деталей клиенту не передаём.
    states = {
        "42501": (403, "Недостаточно прав"),
        "P0001": (409, exc.diag.message_primary),
        "P0002": (404, exc.diag.message_primary),
        "23505": (409, "Запись с таким ключом уже существует"),
        "23503": (409, "Связанная запись отсутствует или ещё используется"),
        "23514": (422, "Операция нарушает бизнес-ограничение"),
        "23502": (422, "Отсутствует обязательное значение"),
        "40001": (409, "Конфликт транзакций. Повторите операцию"),
        "40P01": (409, "Конфликт блокировок. Повторите операцию"),
    }
    status, detail = states.get(exc.sqlstate, (503, "Ошибка при обращении к базе"))
    return JSONResponse(status_code=status, content={"detail": detail})


@app.post("/users", status_code=201)
def register(data: Registration, connection: Connection):
    token = secrets.token_urlsafe(32)
    user_id = value(connection, "SELECT register_user(%s,%s,%s)", (data.login, data.display_name, token_digest(token)))
    return {"id": user_id, "token": token}


@app.get("/users/me")
def profile(actor: Actor, connection: Connection):
    return found(connection.execute("SELECT * FROM users WHERE id=%s", (actor,)).fetchone())


@app.put("/users/me")
def update_profile(data: NameInput, actor: Actor, connection: Connection):
    value(connection, "SELECT change_user(%s,%s)", (actor, data.name))
    return {"id": actor}


@app.delete("/users/me")
def delete_profile(actor: Actor, connection: Connection):
    value(connection, "SELECT change_user(%s,NULL)", (actor,))
    return {"id": actor}


@app.post("/organizations", status_code=201)
def create_org(data: OrganizationInput, actor: Actor, connection: Connection):
    return {"id": value(connection, "SELECT create_organization(%s,%s,%s)", (actor, data.slug, data.name))}


@app.get("/organizations")
def organizations(actor: Actor, connection: Connection, page: Annotated[Page, Query()]):
    direction = "DESC" if page.order == "newest" else "ASC"
    return connection.execute(
        f"""SELECT o.* FROM organizations o JOIN organization_members m ON m.organization_id=o.id
            WHERE m.user_id=%s ORDER BY o.id {direction} LIMIT %s OFFSET %s""",
        (actor, page.limit, page.offset),
    ).fetchall()


@app.get("/organizations/{org}")
def organization(org: int, actor: Actor, connection: Connection):
    return found(connection.execute(
        """SELECT o.* FROM organizations o JOIN organization_members m ON m.organization_id=o.id
           WHERE o.id=%s AND m.user_id=%s""", (org, actor)
    ).fetchone())


@app.put("/organizations/{org}")
def update_org(org: int, data: NameInput, actor: Actor, connection: Connection):
    value(connection, "SELECT change_organization(%s,%s,%s)", (actor, org, data.name))
    return {"id": org}


@app.delete("/organizations/{org}")
def delete_org(org: int, actor: Actor, connection: Connection):
    value(connection, "SELECT change_organization(%s,%s,NULL)", (actor, org))
    return {"id": org}


@app.put("/organizations/{org}/members/{user}")
def invite(org: int, user: int, actor: Actor, connection: Connection):
    value(connection, "SELECT add_org_member(%s,%s,%s)", (actor, org, user))
    return {"user_id": user}


@app.post("/repositories", status_code=201)
def create_repo(data: RepositoryInput, actor: Actor, connection: Connection):
    repo = value(connection, "SELECT create_repository(%s,%s,%s,%s)", (actor, data.organization_id, data.slug, data.description))
    return {"id": repo}


@app.get("/repositories")
def repositories(actor: Actor, connection: Connection, page: Annotated[Page, Query()], organization_id: int | None = None):
    direction = "DESC" if page.order == "newest" else "ASC"
    return connection.execute(
        f"""SELECT r.* FROM repositories r JOIN repository_members m ON m.repository_id=r.id
            WHERE m.user_id=%s AND (%s::bigint IS NULL OR r.organization_id=%s)
            ORDER BY r.created_at {direction}, r.id {direction} LIMIT %s OFFSET %s""",
        (actor, organization_id, organization_id, page.limit, page.offset),
    ).fetchall()


@app.get("/repositories/{repo}")
def repository(repo: int, actor: Actor, connection: Connection):
    read_access(connection, actor, repo)
    return found(connection.execute("SELECT * FROM repositories WHERE id=%s", (repo,)).fetchone())


@app.put("/repositories/{repo}")
def update_repo(repo: int, data: DescriptionInput, actor: Actor, connection: Connection):
    value(connection, "SELECT change_repository(%s,%s,%s)", (actor, repo, data.description))
    return {"id": repo}


@app.delete("/repositories/{repo}")
def delete_repo(repo: int, actor: Actor, connection: Connection):
    value(connection, "SELECT change_repository(%s,%s,NULL)", (actor, repo))
    return {"id": repo}


@app.put("/repositories/{repo}/members/{user}")
def set_member(repo: int, user: int, data: MemberInput, actor: Actor, connection: Connection):
    value(connection, "SELECT set_repo_member(%s,%s,%s,%s)", (actor, repo, user, data.role))
    return {"user_id": user, "role": data.role}


@app.delete("/repositories/{repo}/members/{user}")
def remove_member(repo: int, user: int, actor: Actor, connection: Connection):
    value(connection, "SELECT set_repo_member(%s,%s,%s,NULL)", (actor, repo, user))
    return {"user_id": user}


@app.post("/repositories/{repo}/commits", status_code=201)
def add_commit(repo: int, data: CommitInput, actor: Actor, connection: Connection):
    value(connection, "SELECT import_commit(%s,%s,%s,%s,%s,%s::text[])",
          (actor, repo, data.sha, data.message, data.committed_at, data.parents))
    return {"sha": data.sha}


@app.get("/repositories/{repo}/commits")
def commits(repo: int, actor: Actor, connection: Connection, page: Annotated[Page, Query()]):
    read_access(connection, actor, repo)
    direction = "DESC" if page.order == "newest" else "ASC"
    return connection.execute(
        f"""SELECT c.*, ARRAY(SELECT cp.parent_sha FROM commit_parents cp WHERE cp.repository_id=c.repository_id
            AND cp.child_sha=c.sha ORDER BY cp.position) AS parents
            FROM commits c WHERE repository_id=%s ORDER BY committed_at {direction}, sha {direction} LIMIT %s OFFSET %s""",
        (repo, page.limit, page.offset),
    ).fetchall()


@app.post("/repositories/{repo}/branches", status_code=201)
def branch(repo: int, data: BranchInput, actor: Actor, connection: Connection):
    value(connection, "SELECT create_branch(%s,%s,%s,%s)", (actor, repo, data.name, data.head_sha))
    return {"name": data.name}


@app.get("/repositories/{repo}/branches")
def branches(repo: int, actor: Actor, connection: Connection, page: Annotated[Page, Query()]):
    read_access(connection, actor, repo)
    direction = "DESC" if page.order == "newest" else "ASC"
    return connection.execute(
        f"SELECT * FROM branches WHERE repository_id=%s ORDER BY name {direction} LIMIT %s OFFSET %s",
        (repo, page.limit, page.offset),
    ).fetchall()


@app.put("/repositories/{repo}/branch-head")
def advance(repo: int, name: Branch, data: AdvanceInput, actor: Actor, connection: Connection):
    value(connection, "SELECT advance_branch(%s,%s,%s,%s,%s)", (actor, repo, name, data.expected_sha, data.new_sha))
    return {"head_sha": data.new_sha}


@app.post("/repositories/{repo}/issues", status_code=201)
def create_issue(repo: int, data: IssueInput, actor: Actor, connection: Connection):
    return {"id": value(connection, "SELECT write_issue(%s,%s,NULL,%s,%s,NULL)", (actor, repo, data.title, data.body))}


@app.get("/repositories/{repo}/issues")
def issues(repo: int, actor: Actor, connection: Connection, page: Annotated[IssuePage, Query()]):
    read_access(connection, actor, repo)
    direction = "DESC" if page.order == "newest" else "ASC"
    return connection.execute(
        f"""SELECT * FROM issue_details WHERE repository_id=%s AND (%s::text IS NULL OR state=%s)
            ORDER BY created_at {direction}, id {direction} LIMIT %s OFFSET %s""",
        (repo, page.state, page.state, page.limit, page.offset),
    ).fetchall()


@app.get("/repositories/{repo}/issues/{issue}")
def issue(repo: int, issue: int, actor: Actor, connection: Connection):
    read_access(connection, actor, repo)
    return found(connection.execute("SELECT * FROM issue_details WHERE repository_id=%s AND id=%s", (repo, issue)).fetchone())


@app.put("/repositories/{repo}/issues/{issue}")
def change_issue(repo: int, issue: int, data: IssueChange, actor: Actor, connection: Connection):
    return {"id": value(connection, "SELECT write_issue(%s,%s,%s,%s,%s,%s)", (actor, repo, issue, data.title, data.body, data.state))}


@app.delete("/repositories/{repo}/issues/{issue}")
def delete_issue(repo: int, issue: int, actor: Actor, connection: Connection):
    return {"id": value(connection, "SELECT write_issue(%s,%s,%s,NULL,NULL,NULL)", (actor, repo, issue))}


@app.post("/repositories/{repo}/pulls", status_code=201)
def create_pull(repo: int, data: PullInput, actor: Actor, connection: Connection):
    return {"id": value(connection, "SELECT open_pull(%s,%s,%s,%s,%s)",
                        (actor, repo, data.title, data.source_branch, data.target_branch))}


@app.get("/repositories/{repo}/pulls")
def pulls(repo: int, actor: Actor, connection: Connection, page: Annotated[PullPage, Query()]):
    read_access(connection, actor, repo)
    direction = "DESC" if page.order == "newest" else "ASC"
    return connection.execute(
        f"""SELECT * FROM pull_overview WHERE repository_id=%s AND (%s::text IS NULL OR state=%s)
            ORDER BY created_at {direction}, id {direction} LIMIT %s OFFSET %s""",
        (repo, page.state, page.state, page.limit, page.offset),
    ).fetchall()


@app.get("/repositories/{repo}/pulls/{pull}")
def pull_detail(repo: int, pull: int, actor: Actor, connection: Connection):
    read_access(connection, actor, repo)
    result = found(connection.execute("SELECT * FROM pull_overview WHERE repository_id=%s AND id=%s", (repo, pull)).fetchone())
    result["reviews"] = connection.execute(
        "SELECT * FROM reviews WHERE pull_id=%s ORDER BY reviewed_at,id", (pull,)
    ).fetchall()
    return result


@app.post("/pulls/{pull}/reviews")
def review(pull: int, data: ReviewInput, actor: Actor, connection: Connection):
    return {"id": value(connection, "SELECT submit_review(%s,%s,%s,%s,%s)",
                        (actor, pull, data.revision, data.decision, data.body))}


@app.post("/pulls/{pull}/refresh")
def refresh(pull: int, actor: Actor, connection: Connection):
    return {"revision": value(connection, "SELECT refresh_pull(%s,%s)", (actor, pull))}


@app.post("/pulls/{pull}/close")
def close(pull: int, actor: Actor, connection: Connection):
    value(connection, "SELECT close_pull(%s,%s)", (actor, pull))
    return {"id": pull}


@app.post("/pulls/{pull}/merge")
def merge(pull: int, actor: Actor, connection: Connection):
    return {"head_sha": value(connection, "SELECT merge_pull(%s,%s)", (actor, pull))}


ReportName = Literal[
    "open_issues", "review_queue", "issue_throughput", "monthly_activity",
    "commit_share", "members_without_commits", "review_latency", "developer_activity"
]


@app.get("/repositories/{repo}/reports/{report}")
def report(repo: int, report: ReportName, actor: Actor, connection: Connection):
    read_access(connection, actor, repo)
    return connection.execute(REPORTS[report], {"repo": repo}).fetchall()
