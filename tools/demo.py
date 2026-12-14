from datetime import datetime, timezone
from hashlib import sha1
import json
from urllib.request import Request, urlopen
from uuid import uuid4


URL = "http://127.0.0.1:8000"


def call(method, path, payload=None, token=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    body = json.dumps(payload).encode() if payload is not None else None
    with urlopen(Request(URL + path, data=body, headers=headers, method=method), timeout=10) as response:
        return json.load(response)


def main():
    # Новые логины в каждом запуске. SHA здесь принадлежат синтетическому учебному примеру.
    tag = uuid4().hex[:8]
    admin = call("POST", "/users", {"login": f"admin-{tag}", "display_name": "Владелец"})
    coder = call("POST", "/users", {"login": f"coder-{tag}", "display_name": "Разработчик"})
    owner, author = admin["token"], coder["token"]
    org = call("POST", "/organizations", {"slug": f"demo-{tag}", "name": "Демонстрационная команда"}, owner)["id"]
    call("PUT", f"/organizations/{org}/members/{coder['id']}", token=owner)
    repo = call("POST", "/repositories", {"organization_id": org, "slug": "example"}, owner)["id"]
    path = f"/repositories/{repo}"
    call("PUT", f"{path}/members/{coder['id']}", {"role": "write"}, owner)
    base, tip = (sha1(f"{tag}-{label}".encode()).hexdigest() for label in ("base", "tip"))
    now = datetime.now(timezone.utc).isoformat()
    call("POST", f"{path}/commits", {"sha": base, "message": "Первый коммит", "committed_at": now}, owner)
    call("PUT", f"{path}/branch-head?name=main", {"expected_sha": None, "new_sha": base}, owner)
    call("POST", f"{path}/issues", {"title": "Добавить поиск задач"}, author)
    call("POST", f"{path}/commits", {"sha": tip, "message": "Добавлен поиск", "committed_at": now, "parents": [base]}, author)
    call("POST", f"{path}/branches", {"name": "feature/search", "head_sha": tip}, author)
    pull = call("POST", f"{path}/pulls", {"title": "Поиск задач", "source_branch": "feature/search"}, author)["id"]
    call("POST", f"/pulls/{pull}/reviews", {"revision": 1, "decision": "approved"}, owner)
    call("POST", f"/pulls/{pull}/merge", token=owner)
    result = call("GET", f"{path}/pulls/{pull}", token=author)
    assert result["state"] == "merged"
    print(json.dumps(result, ensure_ascii=False, indent=2))
    print("Активность команды")
    print(json.dumps(call("GET", f"{path}/reports/developer_activity", token=owner), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
