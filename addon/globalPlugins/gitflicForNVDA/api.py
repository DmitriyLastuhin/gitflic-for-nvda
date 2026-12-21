# GitFlic for NVDA
# The REST client and data helpers in this file use only Python and requests,
# so they can be exercised outside NVDA.  Parts of the overall design follow
# githubForNVDA by Mahadeesh and contributors (GPL v2); see LICENSE.

"""A small, testable client for the documented GitFlic REST API."""

from __future__ import annotations

from dataclasses import dataclass
import mimetypes
import os
import re
import time
from typing import Any, Callable, Iterable
from urllib.parse import quote

import requests


API_ROOT = "https://api.gitflic.ru"
WEB_ROOT = "https://gitflic.ru"
USER_AGENT = "GitFlicForNVDA/0.4.0"
DEFAULT_TIMEOUT = (10, 45)
RETRYABLE_STATUS = frozenset({429, 502, 503, 504})
MAX_RETRIES = 2

_NO_BODY = object()
_I18N_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)+$")
_EXCEPTION_NAME = re.compile(r"\b([A-Za-z0-9_]+Exception)\b")


class ApiError(Exception):
    """A failure that can be explained to the user without exposing a token."""

    def __init__(self, message: str, status: int | None = None, detail: str = ""):
        super().__init__(message)
        self.message = message
        self.status = status
        self.detail = detail

    def __str__(self) -> str:
        return self.message


@dataclass(frozen=True)
class Page:
    items: list
    number: int = 0
    size: int = 0
    total_elements: int = 0
    total_pages: int = 0

    @property
    def has_next(self) -> bool:
        return self.number + 1 < self.total_pages


@dataclass
class BlobContent:
    data: bytes
    truncated: bool


@dataclass
class ChangeSet:
    blobs: list
    truncated: bool = False


def _p(value: Any) -> str:
    return quote(str(value), safe="")


def split_project(full_name: str) -> tuple[str, str]:
    """Split ``owner/project`` and reject anything that is not a project name."""
    text = str(full_name or "").strip()
    parts = text.split("/")
    if len(parts) != 2 or not all(part.strip() for part in parts):
        raise ValueError("Проект нужно указать в виде владелец/название.")
    owner, alias = (part.strip() for part in parts)
    if any(part in (".", "..") for part in (owner, alias)):
        raise ValueError("Недопустимое имя проекта.")
    return owner, alias


def project_api_path(full_name: str) -> str:
    owner, alias = split_project(full_name)
    return f"/project/{_p(owner)}/{_p(alias)}"


def project_web_url(full_name: str) -> str:
    owner, alias = split_project(full_name)
    return f"{WEB_ROOT}/project/{_p(owner)}/{_p(alias)}"


def issue_web_url(full_name: str, local_id: int | str) -> str:
    return f"{project_web_url(full_name)}/issue/{_p(local_id)}"


def merge_request_web_url(full_name: str, local_id: int | str) -> str:
    return f"{project_web_url(full_name)}/merge-request/{_p(local_id)}"


def release_web_url(full_name: str, release_uuid: str) -> str:
    return f"{project_web_url(full_name)}/release/{_p(release_uuid)}"


def pipeline_web_url(full_name: str, local_id: int | str) -> str:
    return f"{project_web_url(full_name)}/ci-cd/pipeline/{_p(local_id)}/"


def job_web_url(full_name: str, local_id: int | str) -> str:
    return f"{project_web_url(full_name)}/ci-cd/job/{_p(local_id)}/"


def _readable(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    text = value.strip()
    if not text or _I18N_KEY.fullmatch(text):
        return ""
    return text


def _server_detail(data: Any) -> str:
    if not isinstance(data, dict):
        return ""
    pieces = []
    for key in ("message", "error", "errorMessage", "title", "detail"):
        value = _readable(data.get(key))
        if value and value not in pieces:
            pieces.append(value)
    if not pieces:
        match = _EXCEPTION_NAME.search(str(data.get("type") or ""))
        if match:
            pieces.append(match.group(1))
    errors = data.get("errors")
    if isinstance(errors, list):
        for error in errors[:8]:
            if not isinstance(error, dict):
                continue
            message = _readable(error.get("message")) or _readable(error.get("defaultMessage"))
            field = _readable(error.get("field"))
            if message:
                pieces.append(f"{field}: {message}" if field else message)
    return "; ".join(pieces)


def friendly_http_error(status: int, data: Any = None) -> ApiError:
    """Turn an HTTP failure into a message that suggests what to do next."""
    detail = _server_detail(data)
    if status == 400:
        message = "GitFlic не принял запрос: проверьте введённые данные."
    elif status == 401:
        message = (
            "GitFlic не принял API-токен. Проверьте токен в настройках GitFlic для NVDA "
            "или создайте новый."
        )
    elif status == 403:
        if "MergeCheckException" in detail:
            message = (
                "GitFlic не разрешил слияние: запрос не прошёл проверки. "
                "Возможно, нужны одобрения или успешные проверки CI."
            )
        else:
            message = (
                "Доступ запрещён. Возможно, у API-токена недостаточно прав "
                "или у вашей учётной записи нет доступа к этому проекту."
            )
    elif status == 404:
        message = "Не найдено. Возможно, объект удалён, переименован или недоступен этой учётной записи."
    elif status == 406:
        message = "GitFlic не может вернуть эти данные в текстовом виде."
    elif status == 409:
        if "MergeRequestAlreadyExistsException" in detail:
            message = (
                "Запрос на слияние с такими ветками уже существует. "
                "Обновите список запросов и откройте его."
            )
        else:
            message = "Действие конфликтует с текущим состоянием объекта. Обновите данные и попробуйте снова."
    elif status == 415:
        message = (
            "GitFlic не принял тип файла. Попробуйте архив (например, zip) "
            "или другой формат, который GitFlic разрешает для вложений релиза."
        )
    elif status == 422:
        message = "GitFlic отклонил данные: проверьте обязательные поля."
    elif status == 429:
        message = "Слишком много запросов к GitFlic. Подождите немного и повторите."
    elif 500 <= status < 600:
        message = f"Ошибка на стороне GitFlic, код {status}. Попробуйте повторить позже."
    else:
        message = f"GitFlic вернул ошибку, код {status}."
    if detail:
        message += f" Ответ сервера: {detail}"
    return ApiError(message, status=status, detail=detail)


def _collection(
    data: Any,
    embedded_keys: Iterable[str] = (),
    top_keys: Iterable[str] = (),
) -> list:
    if not isinstance(data, dict):
        return []
    embedded = data.get("_embedded")
    if isinstance(embedded, dict):
        for key in embedded_keys:
            value = embedded.get(key)
            if isinstance(value, list):
                return value
        # GitFlic occasionally changes the capitalisation of an embedded key.
        lowered = {str(key).lower(): value for key, value in embedded.items()}
        for key in embedded_keys:
            value = lowered.get(str(key).lower())
            if isinstance(value, list):
                return value
        for value in embedded.values():
            if isinstance(value, list):
                return value
    for key in top_keys:
        value = data.get(key)
        if isinstance(value, list):
            return value
    return []


def _page(data: Any, embedded_keys: Iterable[str] = (), top_keys: Iterable[str] = ()) -> Page:
    info = data.get("page") if isinstance(data, dict) else None
    info = info if isinstance(info, dict) else {}
    try:
        number = int(info.get("number", 0) or 0)
        size = int(info.get("size", 0) or 0)
        total_elements = int(info.get("totalElements", 0) or 0)
        total_pages = int(info.get("totalPages", 0) or 0)
    except (TypeError, ValueError):
        number = size = total_elements = total_pages = 0
    return Page(
        items=_collection(data, embedded_keys, top_keys),
        number=number,
        size=size,
        total_elements=total_elements,
        total_pages=total_pages,
    )


class GitFlicClient:
    """Thin wrapper around the GitFlic endpoints used by the add-on.

    ``request_func`` is injectable so the client can be tested without a
    network connection.  The token is kept only in this object and sent only
    to ``base_url``.
    """

    def __init__(
        self,
        token: str,
        base_url: str = API_ROOT,
        request_func: Callable[..., Any] | None = None,
        sleep_func: Callable[[float], None] = time.sleep,
    ):
        token = str(token or "").strip()
        if not token:
            raise ValueError("Не задан API-токен GitFlic.")
        self._token = token
        self.base_url = str(base_url or API_ROOT).rstrip("/")
        self._request_func = request_func or requests.request
        self._sleep = sleep_func

    def __repr__(self) -> str:
        return f"GitFlicClient(base_url={self.base_url!r})"

    def _headers(self, accept: str) -> dict[str, str]:
        return {
            "Authorization": f"token {self._token}",
            "Accept": accept,
            "User-Agent": USER_AGENT,
        }

    def _network_error(self, error: Exception) -> ApiError:
        if isinstance(error, requests.exceptions.Timeout):
            return ApiError("GitFlic не ответил вовремя. Проверьте соединение и повторите попытку.")
        if isinstance(error, requests.exceptions.ConnectionError):
            return ApiError("Не удалось связаться с GitFlic. Проверьте подключение к интернету.")
        return ApiError("Не удалось выполнить запрос к GitFlic. Проверьте соединение и повторите попытку.")

    def _delay(self, response: Any, attempt: int) -> float:
        try:
            value = (getattr(response, "headers", {}) or {}).get("Retry-After")
            if value is not None:
                return max(0.0, min(10.0, float(str(value).strip())))
        except (TypeError, ValueError):
            pass
        return min(5.0, 0.5 * (2 ** attempt))

    def _json(self, method: str, path: str, params: dict | None = None, body: Any = _NO_BODY) -> Any:
        url = self.base_url + path
        headers = self._headers("application/json")
        kwargs: dict[str, Any] = {"headers": headers, "timeout": DEFAULT_TIMEOUT}
        if params is not None:
            kwargs["params"] = {k: v for k, v in params.items() if v is not None}
        if body is not _NO_BODY:
            kwargs["json"] = body
        retries = MAX_RETRIES if method.upper() == "GET" else 0
        response = None
        for attempt in range(retries + 1):
            try:
                response = self._request_func(method.upper(), url, **kwargs)
            except requests.exceptions.RequestException as error:
                if attempt < retries:
                    self._sleep(min(5.0, 0.5 * (2 ** attempt)))
                    continue
                raise self._network_error(error) from None
            except Exception:
                raise ApiError("Не удалось выполнить запрос к GitFlic.") from None
            if getattr(response, "status_code", 0) in RETRYABLE_STATUS and attempt < retries:
                self._sleep(self._delay(response, attempt))
                continue
            break
        if response is None:
            raise ApiError("GitFlic не вернул ответа.")
        status = int(getattr(response, "status_code", 0) or 0)
        if status >= 400:
            try:
                data = response.json()
            except Exception:
                data = None
            raise friendly_http_error(status, data)
        if status == 204:
            return None
        try:
            if hasattr(response, "content") and getattr(response, "content", b"") in (b"", None):
                return None
            return response.json()
        except Exception:
            if hasattr(response, "text") and not str(getattr(response, "text", "") or "").strip():
                return None
            raise ApiError("GitFlic вернул неожиданный ответ.") from None

    # ------------------------------------------------------------------
    # Account and projects
    # ------------------------------------------------------------------

    def me(self) -> dict:
        data = self._json("GET", "/user/me")
        if not isinstance(data, dict):
            raise ApiError("GitFlic вернул неожиданные сведения о пользователе.")
        return data

    def projects(self, scope: str = "my", query: str = "", page: int = 0, size: int = 30) -> Page:
        path = "/project/my" if scope == "my" else "/project"
        params: dict[str, Any] = {"page": page, "size": size}
        if query and query.strip():
            params["q"] = query.strip()
        return _page(self._json("GET", path, params=params), ("projectList",))

    def project(self, full_name: str) -> dict:
        data = self._json("GET", project_api_path(full_name))
        if not isinstance(data, dict):
            raise ApiError("GitFlic вернул неожиданные сведения о проекте.")
        return data

    # ------------------------------------------------------------------
    # Branches, files and commits
    # ------------------------------------------------------------------

    def branches(self, full_name: str, page: int = 0, size: int = 100) -> Page:
        return _page(
            self._json("GET", project_api_path(full_name) + "/branch", params={"page": page, "size": size}),
            ("branchList",),
        )

    def branches_all(self, full_name: str, max_items: int = 1000) -> list:
        return self._collect(lambda number: self.branches(full_name, number, 100), max_items=max_items)[0]

    def branch(self, full_name: str, name: str) -> dict:
        data = self._json("GET", project_api_path(full_name) + "/branch", params={"name": name})
        items = _collection(data, ("branchList",))
        if items:
            return items[0]
        if isinstance(data, dict) and data.get("name"):
            return data
        raise ApiError(f"Ветка «{name}» не найдена.")

    def branch_head(self, full_name: str, name: str) -> str:
        branch = self.branch(full_name, name)
        commit = branch.get("lastCommit") if isinstance(branch, dict) else None
        commit_hash = commit.get("hash") if isinstance(commit, dict) else None
        if not commit_hash:
            commit_hash = branch.get("hash") if isinstance(branch, dict) else None
        if not commit_hash:
            raise ApiError(f"Не удалось определить последний коммит ветки «{name}».")
        return str(commit_hash)

    def files(self, full_name: str, branch: str, path: str = "", page: int = 0, size: int = 30) -> Page:
        params: dict[str, Any] = {"branch": branch, "page": page, "size": size}
        if path:
            params["filepath"] = path
        return _page(
            self._json("GET", project_api_path(full_name) + "/files", params=params),
            ("apiFileInfoTupleList",),
        )

    def commits(self, full_name: str, branch: str, page: int = 0, size: int = 30) -> Page:
        return _page(
            self._json(
                "GET",
                project_api_path(full_name) + "/commits",
                params={"branch": branch, "page": page, "size": size},
            ),
            ("commitList",),
        )

    # ------------------------------------------------------------------
    # Raw blobs and downloads
    # ------------------------------------------------------------------

    def _raw_response(self, path: str, params: dict | None = None):
        url = self.base_url + path
        kwargs: dict[str, Any] = {
            "headers": self._headers("*/*"),
            "params": params or {},
            "timeout": DEFAULT_TIMEOUT,
            "stream": True,
        }
        try:
            response = self._request_func("GET", url, **kwargs)
        except requests.exceptions.RequestException as error:
            raise self._network_error(error) from None
        except Exception:
            raise ApiError("Не удалось выполнить запрос к GitFlic.") from None
        status = int(getattr(response, "status_code", 0) or 0)
        if status >= 400:
            try:
                data = response.json()
            except Exception:
                data = None
            try:
                response.close()
            except Exception:
                pass
            raise friendly_http_error(status, data)
        return response

    def fetch_blob(self, full_name: str, commit_hash: str, path: str, max_bytes: int = 1024 * 1024) -> BlobContent:
        """Read up to ``max_bytes`` from the text blob endpoint."""
        response = self._raw_response(
            project_api_path(full_name) + "/blob",
            {"commitHash": commit_hash, "file": path},
        )
        chunks: list[bytes] = []
        total = 0
        truncated = False
        try:
            for chunk in response.iter_content(64 * 1024):
                if not chunk:
                    continue
                if total + len(chunk) > max_bytes:
                    chunks.append(chunk[: max_bytes - total])
                    total = max_bytes
                    truncated = True
                    break
                chunks.append(chunk)
                total += len(chunk)
        except requests.exceptions.RequestException as error:
            raise self._network_error(error) from None
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                close()
        return BlobContent(data=b"".join(chunks), truncated=truncated)

    def download_blob(self, full_name: str, commit_hash: str, path: str, destination: str) -> int:
        """Save a blob to ``destination`` atomically and return its byte size."""
        response = self._raw_response(
            project_api_path(full_name) + "/blob/download",
            {"commitHash": commit_hash, "file": path},
        )
        return self._save_response(response, destination)

    def _save_response(self, response: Any, destination: str) -> int:
        """Stream a response into ``destination`` through a temporary .part file."""
        destination = os.path.abspath(destination)
        folder = os.path.dirname(destination)
        os.makedirs(folder, exist_ok=True)
        temporary = destination + ".part"
        total = 0
        try:
            with open(temporary, "wb") as stream:
                for chunk in response.iter_content(128 * 1024):
                    if chunk:
                        stream.write(chunk)
                        total += len(chunk)
            os.replace(temporary, destination)
            return total
        except requests.exceptions.RequestException as error:
            raise self._network_error(error) from None
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                close()
            if os.path.exists(temporary):
                try:
                    os.remove(temporary)
                except OSError:
                    pass

    # ------------------------------------------------------------------
    # Issues
    # ------------------------------------------------------------------

    def issues(self, full_name: str, status: str | None = None, page: int = 0, size: int = 30) -> Page:
        params: dict[str, Any] = {"page": page, "size": size}
        if status:
            params["status"] = status
        return _page(
            self._json("GET", project_api_path(full_name) + "/issue", params=params),
            ("issueModelList",),
        )

    def issue(self, full_name: str, local_id: int | str) -> dict:
        data = self._json("GET", project_api_path(full_name) + f"/issue/{_p(local_id)}")
        if not isinstance(data, dict):
            raise ApiError("GitFlic вернул неожиданные сведения о задаче.")
        return data

    def issue_notes(self, full_name: str, local_id: int | str, page: int = 0, size: int = 100) -> Page:
        return _page(
            self._json(
                "GET",
                project_api_path(full_name) + f"/issue-discussion/{_p(local_id)}",
                params={"page": page, "size": size},
            ),
            ("IssueDiscussionList", "issueDiscussionList"),
        )

    def issue_notes_all(self, full_name: str, local_id: int | str, max_items: int = 1000) -> tuple[list, bool]:
        return self._collect(lambda number: self.issue_notes(full_name, local_id, number, 100), max_items=max_items)

    def create_issue(self, full_name: str, title: str, description: str) -> dict:
        title = str(title or "").strip()
        if not title:
            raise ValueError("Название задачи не может быть пустым.")
        body = {"title": title, "description": str(description or ""), "assignedUsers": []}
        return self._json("POST", project_api_path(full_name) + "/issue", body=body)

    def edit_issue(
        self,
        full_name: str,
        local_id: int | str,
        *,
        title: str | None = None,
        description: str | None = None,
        status: str | None = None,
    ) -> dict:
        current = self.issue(full_name, local_id)
        body = issue_edit_body(current, title=title, description=description, status=status)
        data = self._json(
            "PUT",
            project_api_path(full_name) + f"/issue/{_p(local_id)}/edit",
            body=body,
        )
        if not isinstance(data, dict):
            raise ApiError("GitFlic не вернул изменённую задачу.")
        return data

    def add_issue_comment(self, full_name: str, local_id: int | str, text: str) -> Any:
        text = str(text or "").strip()
        if not text:
            raise ValueError("Текст комментария не может быть пустым.")
        return self._json(
            "POST",
            project_api_path(full_name) + f"/issue-discussion/{_p(local_id)}/create",
            body={"note": text},
        )

    # ------------------------------------------------------------------
    # Merge requests
    # ------------------------------------------------------------------

    def merge_requests(self, full_name: str, status: str | None = None, page: int = 0, size: int = 30) -> Page:
        params: dict[str, Any] = {"page": page, "size": size}
        if status:
            params["status"] = status
        return _page(
            self._json("GET", project_api_path(full_name) + "/merge-request/list", params=params),
            ("mergeRequestModelList",),
        )

    def merge_request(self, full_name: str, local_id: int | str) -> dict:
        data = self._json("GET", project_api_path(full_name) + f"/merge-request/{_p(local_id)}")
        if not isinstance(data, dict):
            raise ApiError("GitFlic вернул неожиданные сведения о запросе на слияние.")
        return data

    def merge_request_changes(self, full_name: str, local_id: int | str, page: int = 0, size: int = 100) -> Page:
        return _page(
            self._json(
                "GET",
                project_api_path(full_name) + f"/merge-request/{_p(local_id)}/changes",
                params={"page": page, "size": size},
            ),
            top_keys=("commitBlobs",),
        )

    def merge_request_changes_all(
        self, full_name: str, local_id: int | str, max_items: int = 500
    ) -> ChangeSet:
        items, truncated = self._collect(
            lambda number: self.merge_request_changes(full_name, local_id, number, 100),
            max_items=max_items,
        )
        return ChangeSet(blobs=items, truncated=truncated)

    def expand_merge_request_changes(
        self,
        full_name: str,
        local_id: int | str,
        changes: ChangeSet,
        merge_request: dict | None = None,
        max_expand: int = 40,
    ) -> ChangeSet:
        """Ask the server for lines of collapsed text files.

        GitFlic returns large diff files collapsed by default.  The compare
        endpoint expands one file at a time, so the number of extra requests
        is deliberately bounded.
        """
        mr = merge_request if isinstance(merge_request, dict) else self.merge_request(full_name, local_id)
        source = mr.get("sourceBranch") if isinstance(mr.get("sourceBranch"), dict) else {}
        target = mr.get("targetBranch") if isinstance(mr.get("targetBranch"), dict) else {}
        base_hash = target.get("hash")
        compare_hash = source.get("hash")
        if not base_hash or not compare_hash or not isinstance(changes, ChangeSet):
            return changes
        expanded = []
        attempted = 0
        for blob in changes.blobs:
            if not isinstance(blob, dict):
                expanded.append(blob)
                continue
            lines = blob.get("lines")
            def count(key: str) -> int:
                try:
                    return int(blob.get(key) or 0)
                except (TypeError, ValueError):
                    return 0

            needs_expansion = not lines and not blob.get("isBinary") and not blob.get("isImg") and (
                bool(blob.get("isCollapsed")) or bool(blob.get("isLarge"))
                or bool(count("addedLinesCount")) or bool(count("removedLinesCount"))
            )
            if not needs_expansion or attempted >= max_expand:
                expanded.append(blob)
                continue
            path = blob.get("filePath") or (
                blob.get("oldPath") if blob.get("newPath") == "/dev/null" else blob.get("newPath")
            )
            if not path:
                expanded.append(blob)
                continue
            attempted += 1
            try:
                detail = self._json(
                    "GET",
                    project_api_path(full_name) + "/branch/compare/file",
                    params={"filePath": path, "baseHash": base_hash, "compareHash": compare_hash},
                )
            except ApiError:
                expanded.append(blob)
                continue
            if not isinstance(detail, dict) or not detail.get("lines"):
                expanded.append(blob)
                continue
            # If the branch changed while loading, do not silently show a
            # different diff under the old heading.
            if (
                detail.get("id") not in (None, blob.get("id"))
                or detail.get("addedLinesCount") not in (None, blob.get("addedLinesCount"))
                or detail.get("removedLinesCount") not in (None, blob.get("removedLinesCount"))
            ):
                expanded.append(blob)
                continue
            merged = dict(blob)
            merged["headers"] = detail.get("headers", blob.get("headers"))
            merged["lines"] = detail.get("lines")
            merged["isCollapsed"] = bool(detail.get("isCollapsed"))
            merged["isLarge"] = bool(detail.get("isLarge"))
            expanded.append(merged)
        return ChangeSet(blobs=expanded, truncated=changes.truncated)

    def merge_request_discussions(
        self, full_name: str, local_id: int | str, page: int = 0, size: int = 100
    ) -> Page:
        return _page(
            self._json(
                "GET",
                project_api_path(full_name) + f"/merge-request/{_p(local_id)}/discussions",
                params={"page": page, "size": size},
            ),
            ("restDiscussionModelList",),
        )

    def merge_request_discussions_all(
        self, full_name: str, local_id: int | str, max_items: int = 500
    ) -> tuple[list, bool]:
        return self._collect(
            lambda number: self.merge_request_discussions(full_name, local_id, number, 100),
            max_items=max_items,
        )

    def add_merge_request_comment(self, full_name: str, local_id: int | str, text: str) -> Any:
        text = str(text or "").strip()
        if not text:
            raise ValueError("Текст комментария не может быть пустым.")
        return self._json(
            "POST",
            project_api_path(full_name) + f"/merge-request/{_p(local_id)}/discussions/create",
            body={"message": text},
        )

    def reply_to_merge_request_discussion(
        self,
        full_name: str,
        local_id: int | str,
        discussion_uuid: str,
        message: str,
    ) -> dict:
        """Add a reply to an existing merge-request discussion."""
        message = str(message or "").strip()
        if not message:
            raise ValueError("Текст ответа не может быть пустым.")
        discussion_uuid = str(discussion_uuid or "").strip()
        if not discussion_uuid:
            raise ValueError("Не указан идентификатор обсуждения.")
        data = self._json(
            "POST",
            project_api_path(full_name) + f"/merge-request/{_p(local_id)}/discussions/reply",
            body={"discussionUuid": discussion_uuid, "message": message},
        )
        if not isinstance(data, dict):
            raise ApiError("GitFlic не вернул сведения об ответе.")
        return data

    def resolve_merge_request_discussion(
        self,
        full_name: str,
        local_id: int | str,
        discussion_uuid: str,
    ) -> dict:
        """Close (resolve) a merge-request discussion."""
        discussion_uuid = str(discussion_uuid or "").strip()
        if not discussion_uuid:
            raise ValueError("Не указан идентификатор обсуждения.")
        data = self._json(
            "POST",
            project_api_path(full_name)
            + f"/merge-request/{_p(local_id)}/discussions/resolve/{_p(discussion_uuid)}",
            body={},
        )
        if not isinstance(data, dict):
            raise ApiError("GitFlic не вернул сведения о закрытии обсуждения.")
        return data

    def merge_merge_request(self, full_name: str, local_id: int | str, commit_message: str | None = None) -> dict:
        """Merge an open merge request. The caller is responsible for confirmation."""
        body: dict[str, Any] = {}
        if commit_message and commit_message.strip():
            body["commitMessage"] = commit_message.strip()
        data = self._json(
            "POST",
            project_api_path(full_name) + f"/merge-request/{_p(local_id)}/merge",
            body=body,
        )
        if not isinstance(data, dict):
            raise ApiError("GitFlic не вернул сведения о результате слияния.")
        return data

    def close_merge_request(self, full_name: str, local_id: int | str) -> dict:
        data = self._json(
            "POST",
            project_api_path(full_name) + f"/merge-request/{_p(local_id)}/close",
            body={},
        )
        if not isinstance(data, dict):
            raise ApiError("GitFlic не вернул сведения о закрытом запросе на слияние.")
        return data

    def toggle_merge_request_approval(self, full_name: str, local_id: int | str) -> bool:
        """Toggle the current user's approval and return its new state.

        GitFlic offers one documented endpoint for both approving and
        withdrawing approval; its ``approved`` field is the resulting state.
        """
        data = self._json(
            "POST",
            project_api_path(full_name) + f"/merge-request/{_p(local_id)}/approve",
            body={},
        )
        if not isinstance(data, dict) or not isinstance(data.get("approved"), bool):
            raise ApiError("GitFlic не вернул состояние одобрения запроса на слияние.")
        return data["approved"]

    def edit_merge_request(
        self,
        full_name: str,
        local_id: int | str,
        *,
        title: str | None = None,
        description: str | None = None,
    ) -> dict:
        """Change the title and/or description, preserving the other fields."""
        if title is None and description is None:
            raise ValueError("Не указаны изменения запроса на слияние.")
        current = self.merge_request(full_name, local_id)
        body = merge_request_edit_body(current, title=title, description=description)
        data = self._json(
            "PUT",
            project_api_path(full_name) + "/merge-request",
            body=body,
        )
        if not isinstance(data, dict):
            raise ApiError("GitFlic не вернул изменённый запрос на слияние.")
        return data

    def create_merge_request(
        self,
        full_name: str,
        title: str,
        description: str,
        source_branch: str,
        target_branch: str,
        *,
        squash_commit: bool = False,
        remove_source_branch: bool = False,
    ) -> dict:
        """Create a merge request between existing branches of one project.

        At the time of testing GitFlic created the request but answered HTTP
        500 (NullPointerException).  Therefore, after that error we check
        whether a new matching open request has actually appeared.  The
        non-idempotent POST is never repeated automatically: a duplicate
        attempt is rejected by GitFlic with 409.
        """
        title = str(title or "").strip()
        if not title:
            raise ValueError("Название запроса на слияние не может быть пустым.")
        source_branch = str(source_branch or "").strip()
        target_branch = str(target_branch or "").strip()
        if not source_branch or not target_branch:
            raise ValueError("Укажите исходную и целевую ветки.")
        if source_branch == target_branch:
            raise ValueError("Исходная и целевая ветки должны различаться.")
        project = self.project(full_name)
        project_id = project.get("id") if isinstance(project, dict) else None
        if not project_id:
            raise ApiError("GitFlic не вернул идентификатор проекта.")
        body = {
            "title": title,
            "description": str(description or ""),
            "sourceBranch": {"id": source_branch},
            "targetBranch": {"id": target_branch},
            "sourceProject": {"id": project_id},
            "targetProject": {"id": project_id},
            "squashCommit": bool(squash_commit),
            "removeSourceBranch": bool(remove_source_branch),
            "assignedUsers": [],
        }
        known_ids = self._open_merge_request_ids(full_name)
        try:
            data = self._json(
                "POST",
                project_api_path(full_name) + "/merge-request",
                body=body,
            )
        except ApiError as error:
            if error.status != 500:
                raise
            created = self._find_new_open_merge_request(
                full_name, known_ids, title, source_branch, target_branch
            )
            if created is not None:
                return created
            raise
        if not isinstance(data, dict):
            raise ApiError("GitFlic не вернул сведения о созданном запросе на слияние.")
        return data

    def _open_merge_request_ids(self, full_name: str) -> set[str]:
        items, _truncated = self._collect(
            lambda number: self.merge_requests(full_name, status="OPENED", page=number, size=100),
            max_items=1000,
        )
        return {
            str(item.get("localId"))
            for item in items
            if isinstance(item, dict) and item.get("localId") is not None
        }

    def _find_new_open_merge_request(
        self,
        full_name: str,
        known_ids: set[str],
        title: str,
        source_branch: str,
        target_branch: str,
    ) -> dict | None:
        try:
            items, _truncated = self._collect(
                lambda number: self.merge_requests(full_name, status="OPENED", page=number, size=100),
                max_items=1000,
            )
        except ApiError:
            return None
        candidates = []
        for item in items:
            if not isinstance(item, dict):
                continue
            if str(item.get("localId")) in known_ids:
                continue
            if str(item.get("title") or "").strip() != title:
                continue
            source = item.get("sourceBranch") if isinstance(item.get("sourceBranch"), dict) else {}
            target = item.get("targetBranch") if isinstance(item.get("targetBranch"), dict) else {}
            if str(source.get("id") or "") != source_branch or str(target.get("id") or "") != target_branch:
                continue
            candidates.append(item)
        if not candidates:
            return None
        try:
            return max(candidates, key=lambda item: int(item.get("localId") or 0))
        except (TypeError, ValueError):
            return candidates[-1]

    # ------------------------------------------------------------------
    # Releases
    # ------------------------------------------------------------------

    def releases(self, full_name: str, page: int = 0, size: int = 30) -> Page:
        return _page(
            self._json(
                "GET",
                project_api_path(full_name) + "/release",
                params={"page": page, "size": size},
            ),
            ("releaseTagModelList",),
        )

    def release(self, full_name: str, release_uuid: str) -> dict:
        data = self._json("GET", project_api_path(full_name) + f"/release/{_p(release_uuid)}")
        if not isinstance(data, dict):
            raise ApiError("GitFlic вернул неожиданные сведения о релизе.")
        return data

    def create_release(
        self,
        full_name: str,
        title: str,
        tag_name: str,
        description: str = "",
        *,
        pre_release: bool = False,
        attach_project_archive: bool = False,
        project_archive_format: str = "zip",
    ) -> dict:
        """Create a release for an existing tag."""
        title = str(title or "").strip()
        tag_name = str(tag_name or "").strip()
        if not title:
            raise ValueError("Название релиза не может быть пустым.")
        if not tag_name:
            raise ValueError("Укажите тег релиза.")
        body: dict[str, Any] = {
            "title": title,
            "description": str(description or ""),
            "tagName": tag_name,
            "preRelease": bool(pre_release),
            "attachProjectArchive": bool(attach_project_archive),
        }
        if attach_project_archive:
            body["projectArchiveFormat"] = str(project_archive_format or "zip").strip() or "zip"
        data = self._json("POST", project_api_path(full_name) + "/release", body=body)
        if not isinstance(data, dict):
            raise ApiError("GitFlic не вернул сведения о созданном релизе.")
        return data

    def edit_release(
        self,
        full_name: str,
        release_uuid: str,
        *,
        title: str | None = None,
        description: str | None = None,
        tag_name: str | None = None,
        pre_release: bool | None = None,
    ) -> dict:
        """Change release fields, keeping unspecified fields from the current release."""
        if title is None and description is None and tag_name is None and pre_release is None:
            raise ValueError("Не указаны изменения релиза.")
        current = self.release(full_name, release_uuid)
        body = release_edit_body(
            current,
            title=title,
            description=description,
            tag_name=tag_name,
            pre_release=pre_release,
        )
        data = self._json(
            "PUT",
            project_api_path(full_name) + f"/release/{_p(release_uuid)}",
            body=body,
        )
        if not isinstance(data, dict):
            raise ApiError("GitFlic не вернул изменённый релиз.")
        return data

    def add_release_file(self, full_name: str, release_uuid: str, path: str) -> dict:
        """Upload one file to a release as multipart and return the updated release."""
        path = os.fspath(path)
        if not os.path.isfile(path):
            raise ValueError("Файл для загрузки не найден.")
        filename = os.path.basename(path)
        content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
        url = self.base_url + project_api_path(full_name) + f"/release/{_p(release_uuid)}/file"
        try:
            stream = open(path, "rb")
        except OSError as error:
            raise ApiError("Не удалось открыть файл для загрузки: " + str(error)) from None
        try:
            try:
                response = self._request_func(
                    "POST",
                    url,
                    headers=self._headers("application/json"),
                    files={"files": (filename, stream, content_type)},
                    timeout=DEFAULT_TIMEOUT,
                )
            except requests.exceptions.RequestException as error:
                raise self._network_error(error) from None
            except Exception:
                raise ApiError("Не удалось выполнить запрос к GitFlic.") from None
        finally:
            stream.close()
        status = int(getattr(response, "status_code", 0) or 0)
        if status >= 400:
            try:
                data = response.json()
            except Exception:
                data = None
            raise friendly_http_error(status, data)
        try:
            data = response.json()
        except Exception:
            raise ApiError("GitFlic вернул неожиданный ответ.") from None
        if not isinstance(data, dict):
            raise ApiError("GitFlic не вернул сведения о релизе после загрузки вложения.")
        return data

    # ------------------------------------------------------------------
    # CI/CD pipelines and jobs (read only)
    # ------------------------------------------------------------------

    def pipelines(
        self,
        full_name: str,
        *,
        branch: str | None = None,
        tag: str | None = None,
        page: int = 0,
        size: int = 30,
    ) -> Page:
        params: dict[str, Any] = {"page": page, "size": size}
        if branch:
            params["branch"] = branch
        if tag:
            params["tag"] = tag
        return _page(
            self._json("GET", project_api_path(full_name) + "/cicd/pipeline", params=params),
            ("restPipelineModelList",),
        )

    def pipeline_jobs(
        self,
        full_name: str,
        pipeline_local_id: int | str,
        page: int = 0,
        size: int = 100,
    ) -> Page:
        return _page(
            self._json(
                "GET",
                project_api_path(full_name) + f"/cicd/pipeline/{_p(pipeline_local_id)}/jobs",
                params={"page": page, "size": size},
            ),
            ("restPipelineJobModelList",),
        )

    def job(self, full_name: str, local_id: int | str) -> dict:
        data = self._json("GET", project_api_path(full_name) + f"/cicd/job/{_p(local_id)}")
        if not isinstance(data, dict):
            raise ApiError("GitFlic вернул неожиданные сведения о задаче CI/CD.")
        return data

    # ------------------------------------------------------------------
    # Pagination helper
    # ------------------------------------------------------------------

    def _collect(self, fetch: Callable[[int], Page], max_items: int = 1000) -> tuple[list, bool]:
        """Collect pages until the end, the item limit, or an empty page.

        The returned bool is True when the server still had more items than
        were collected because of ``max_items``.
        """
        items: list = []
        number = 0
        seen_pages: set[int] = set()
        truncated = False
        while True:
            if number in seen_pages:
                break
            seen_pages.add(number)
            page = fetch(number)
            if not page.items:
                break
            remaining = max_items - len(items)
            if remaining <= 0:
                truncated = True
                break
            if len(page.items) > remaining:
                items.extend(page.items[:remaining])
                truncated = True
                break
            items.extend(page.items)
            if not page.has_next:
                break
            next_number = page.number + 1
            if next_number <= number:
                # A few list endpoints omit/zero their page number; advance by
                # our own counter in that case.
                next_number = number + 1
            number = next_number
        return items, truncated


def issue_edit_body(
    current: dict,
    *,
    title: str | None = None,
    description: str | None = None,
    status: str | None = None,
) -> dict:
    """Build a complete edit body, because PUT /issue/{id}/edit replaces all fields.

    Assignees and labels are copied by id from the current issue so that a
    status-only change cannot silently wipe them.
    """
    current = current if isinstance(current, dict) else {}
    body: dict[str, Any] = {
        "title": str(current.get("title") or "") if title is None else str(title),
        "description": str(current.get("description") or "") if description is None else str(description),
        "assignedUsers": [
            {"id": user.get("id")}
            for user in (current.get("assignedUsers") or [])
            if isinstance(user, dict) and user.get("id")
        ],
    }
    status_id = status
    if not status_id and isinstance(current.get("status"), dict):
        status_id = current["status"].get("id")
    if status_id:
        body["status"] = {"id": status_id}
    labels = [
        {"id": label.get("id")}
        for label in (current.get("labels") or [])
        if isinstance(label, dict) and label.get("id")
    ]
    if labels:
        body["labels"] = labels
    return body


def merge_request_edit_body(
    current: dict,
    *,
    title: str | None = None,
    description: str | None = None,
) -> dict:
    """Build the complete body for PUT /merge-request.

    Only the title and description are meant to be editable here.  The
    target branch and project references are required by the endpoint, so
    they are copied from the current merge request; the source branch cannot
    be changed by this operation.  The squash and branch-removal flags are
    preserved as well.
    """
    current = current if isinstance(current, dict) else {}
    ident = current.get("id")
    target = current.get("targetBranch") if isinstance(current.get("targetBranch"), dict) else {}
    source_project = (
        current.get("sourceProject") if isinstance(current.get("sourceProject"), dict) else {}
    )
    target_project = (
        current.get("targetProject") if isinstance(current.get("targetProject"), dict) else {}
    )
    target_id = target.get("id") or target.get("title")
    source_project_id = source_project.get("id")
    target_project_id = target_project.get("id")
    if not ident or not target_id or not source_project_id or not target_project_id:
        raise ValueError(
            "GitFlic вернул неполные сведения о запросе на слияние; изменить его нельзя."
        )
    new_title = str(current.get("title") or "") if title is None else str(title).strip()
    if not new_title:
        raise ValueError("Название запроса на слияние не может быть пустым.")
    return {
        "id": ident,
        "title": new_title,
        "description": (
            str(current.get("description") or "") if description is None else str(description)
        ),
        "targetBranch": {"id": target_id},
        "sourceProject": {"id": source_project_id},
        "targetProject": {"id": target_project_id},
        "squashCommit": bool(current.get("squashCommit")),
        "removeSourceBranch": bool(current.get("removeSourceBranch")),
    }


def release_edit_body(
    current: dict,
    *,
    title: str | None = None,
    description: str | None = None,
    tag_name: str | None = None,
    pre_release: bool | None = None,
) -> dict:
    """Build the complete PUT body for editing a release."""
    current = current if isinstance(current, dict) else {}
    new_title = str(current.get("title") or "") if title is None else str(title).strip()
    if not new_title:
        raise ValueError("Название релиза не может быть пустым.")
    new_tag = str(current.get("tagName") or "") if tag_name is None else str(tag_name).strip()
    if not new_tag:
        raise ValueError("Тег релиза не может быть пустым.")
    return {
        "title": new_title,
        "description": (
            str(current.get("description") or "") if description is None else str(description)
        ),
        "tagName": new_tag,
        "preRelease": bool(current.get("preRelease")) if pre_release is None else bool(pre_release),
    }


def parse_project_ref(text: str) -> dict:
    """Parse a GitFlic project, issue or merge-request address.

    Returns a dict with ``kind`` (``project``, ``issue`` or ``merge_request``),
    ``full_name`` and, for issue/MR links, ``number``.  Raises ``ValueError``
    with a speakable explanation when the text is not a supported reference.
    """
    from urllib.parse import unquote, urlparse

    original = str(text or "").strip()
    if not original:
        raise ValueError("Не указан проект или ссылка GitFlic.")
    candidate = original
    if "://" not in candidate and (candidate.startswith("gitflic.ru/") or candidate.startswith("www.gitflic.ru/")):
        candidate = "https://" + candidate
    parsed = None
    if "://" in candidate or candidate.startswith("gitflic.ru/") or candidate.startswith("www.gitflic.ru/"):
        parsed = urlparse(candidate)
        if parsed.scheme.lower() not in ("http", "https"):
            raise ValueError("Поддерживаются только веб-ссылки GitFlic.")
        host = (parsed.hostname or "").lower()
        if host not in ("gitflic.ru", "www.gitflic.ru"):
            raise ValueError("Поддерживаются только ссылки на gitflic.ru и имя проекта вида владелец/название.")
        path = [unquote(part) for part in parsed.path.split("/") if part]
        if "project" not in path:
            raise ValueError("В ссылке нет проекта GitFlic.")
        index = path.index("project")
        parts = path[index + 1 :]
    else:
        raw = candidate.strip("/")
        if " " in raw or "\n" in raw:
            raise ValueError("Укажите проект как владелец/название или вставьте ссылку GitFlic.")
        parts = raw.split("/")
    if len(parts) < 2:
        raise ValueError("Укажите проект как владелец/название, например gitflic/documentation.")
    owner, alias = parts[0].strip(), parts[1].strip()
    if alias.lower().endswith(".git"):
        alias = alias[:-4]
    if not owner or not alias:
        raise ValueError("В ссылке не указаны владелец и название проекта.")
    full_name = f"{owner}/{alias}"
    split_project(full_name)  # same basic validation
    kind = "project"
    number: int | None = None
    rest = parts[2:]
    if len(rest) >= 2 and rest[0].lower() in ("issue", "issues") and rest[1].isdigit():
        kind, number = "issue", int(rest[1])
    elif len(rest) >= 2 and rest[0].lower() in ("merge-request", "merge-requests", "merge_request") and rest[1].isdigit():
        kind, number = "merge_request", int(rest[1])
    return {"kind": kind, "full_name": full_name, "number": number}
