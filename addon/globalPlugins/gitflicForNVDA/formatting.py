# GitFlic for NVDA — pure text formatting helpers.
# This file uses only the Python standard library and can be tested outside NVDA.

"""Turn GitFlic responses into text that is pleasant to listen to."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from html import unescape
from html.parser import HTMLParser
import re
from typing import Any


MAX_MR_TEXT_CHARS = 300_000

_STATUS_NAMES = {
    "OPEN": "Открыто",
    "OPENED": "Открыто",
    "IN_PROGRESS": "В работе",
    "CLOSED": "Закрыто",
    "COMPLETED": "Завершено",
    "MERGED": "Слито",
    "CANCELED": "Отменено",
    "CANCELLED": "Отменено",
    "DRAFT": "Черновик",
}

_BINARY_EXTENSIONS = frozenset({
    ".7z", ".a", ".aab", ".aar", ".ai", ".apk", ".avi", ".bin", ".bmp", ".bz2", ".cab",
    ".class", ".db", ".dex", ".dll", ".dmg", ".doc", ".docx", ".eot", ".eps", ".exe",
    ".flac", ".gif", ".gz", ".ico", ".iso", ".jar", ".jpeg", ".jpg", ".m4a", ".mkv",
    ".mov", ".mp3", ".mp4", ".msi", ".o", ".obj", ".ogg", ".otf", ".pdf", ".png",
    ".ppt", ".pptx", ".psd", ".pyc", ".pyd", ".rar", ".so", ".sqlite", ".tar", ".tgz",
    ".ttf", ".wasm", ".wav", ".webm", ".webp", ".woff", ".woff2", ".xls", ".xlsx",
    ".xz", ".zip",
})


def format_size(num: Any) -> str:
    try:
        value = float(num or 0)
    except (TypeError, ValueError):
        value = 0.0
    if value < 1024:
        return f"{int(value)} Б"
    for unit in ("КБ", "МБ", "ГБ"):
        value /= 1024
        if value < 1024 or unit == "ГБ":
            return f"{value:.1f} {unit}".replace(".", ",")
    return f"{value:.1f} ГБ"  # pragma: no cover - loop always returns


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if not re.match(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}", text):
        # GitFlic sometimes returns a localized human phrase such as
        # "9 time.months time.ago" instead of an ISO timestamp for issues.
        return None
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def format_datetime(value: Any, unknown: str = "дата неизвестна") -> str:
    moment = _parse_iso(value)
    if moment is None:
        return unknown
    try:
        moment = moment.astimezone()
    except (OverflowError, OSError, ValueError):
        pass
    return moment.strftime("%d.%m.%Y, %H:%M")


def format_date(value: Any, unknown: str = "дата неизвестна") -> str:
    moment = _parse_iso(value)
    if moment is None:
        return unknown
    try:
        moment = moment.astimezone()
    except (OverflowError, OSError, ValueError):
        pass
    return moment.strftime("%d.%m.%Y")


class _HTMLText(HTMLParser):
    _BLOCKS = frozenset({"p", "div", "section", "article", "blockquote", "pre", "table", "ul", "ol", "hr"})

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        tag = tag.lower()
        if tag == "br":
            self.parts.append("\n")
        elif tag == "li":
            self.parts.append("\n— ")
        elif tag in ("td", "th"):
            self.parts.append(" | ")
        elif tag in ("h1", "h2", "h3", "h4", "h5", "h6", "p", "div", "pre", "blockquote"):
            self.parts.append("\n")
        elif tag == "img":
            alt = dict(attrs).get("alt")
            if alt:
                self.parts.append(f"[изображение: {alt}]")

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag in self._BLOCKS or tag in ("h1", "h2", "h3", "h4", "h5", "h6", "li"):
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append(" ")

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def _tidy_lines(raw: str) -> str:
    raw = raw.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in raw.split("\n")]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def html_to_text(value: Any) -> str:
    """Convert an HTML comment/description from GitFlic into readable plain text."""
    text = str(value or "")
    if not text:
        return ""
    parser = _HTMLText()
    try:
        parser.feed(text)
        parser.close()
    except Exception:
        return _tidy_lines(unescape(text))
    return _tidy_lines("".join(parser.parts))


def markdown_to_text(value: Any) -> str:
    """Clean HTML fragments often embedded in Markdown, without stripping Markdown."""
    text = str(value or "")
    if not text:
        return ""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"(?i)<br\s*/?>", "\n", text)
    text = re.sub(r"(?i)</?(?:p|div|li|ul|ol|h[1-6]|blockquote|pre|table|tr|td|th)\b[^>]*>", "\n", text)
    text = re.sub(r"(?s)<!--.*?-->", "", text)
    # Leave ordinary angle-bracket autolinks alone.  Only actual GitFlic HTML
    # formatting tags are removed above; all entities are still decoded.
    return _tidy_lines(unescape(text))


def status_title(value: Any) -> str:
    if isinstance(value, str):
        return _STATUS_NAMES.get(value.upper(), value)
    if not isinstance(value, dict):
        return "состояние неизвестно"
    ident = str(value.get("id") or "").strip()
    if ident and ident.upper() in _STATUS_NAMES:
        return _STATUS_NAMES[ident.upper()]
    title = str(value.get("title") or "").strip()
    if title:
        return title
    if ident:
        return ident
    return "состояние неизвестно"


def _display_user(user: Any) -> str:
    if not isinstance(user, dict):
        return ""
    for key in ("fullName", "username", "name"):
        value = str(user.get(key) or "").strip()
        if value:
            return value
    return ""


def _author_name(ident: Any) -> str:
    if not isinstance(ident, dict):
        return ""
    return str(ident.get("name") or ident.get("username") or "").strip()


def _branch_name(branch: Any) -> str:
    if isinstance(branch, str):
        return branch
    if not isinstance(branch, dict):
        return "неизвестно"
    for key in ("title", "id", "name", "alias"):
        value = branch.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "неизвестно"


def _project_ref_from_object(project: Any) -> str:
    if not isinstance(project, dict):
        return ""
    owner = str(project.get("ownerAlias") or "").strip()
    alias = str(project.get("alias") or "").strip()
    if owner and alias:
        return f"{owner}/{alias}"
    return alias or owner


def format_project_list_label(project: dict) -> str:
    owner = ((project.get("owner") or {}).get("alias") if isinstance(project.get("owner"), dict) else "") or ""
    full_name = f"{owner}/{project.get('alias') or ''}".strip("/")
    title = str(project.get("title") or project.get("alias") or "Без названия").strip()
    visibility = "закрытый" if project.get("private") else "публичный"
    archived = ", архивный" if project.get("archived") else ""
    return f"{title} ({full_name}), {visibility}{archived}"


def format_project_text(project: dict) -> str:
    owner = ((project.get("owner") or {}).get("alias") if isinstance(project.get("owner"), dict) else "") or ""
    alias = str(project.get("alias") or "")
    full_name = f"{owner}/{alias}".strip("/")
    lines = [
        f"Проект: {project.get('title') or alias or 'Без названия'}",
        f"Полное имя: {full_name or 'неизвестно'}",
        f"Доступ: {'закрытый' if project.get('private') else 'публичный'}",
        f"Ветка по умолчанию: {project.get('defaultBranch') or 'неизвестна'}",
    ]
    if project.get("language"):
        lines.append(f"Язык проекта: {project.get('language')}")
    if project.get("archived") or project.get("selfArchived"):
        lines.append("Проект архивирован.")
    if project.get("forkedFromId"):
        lines.append(f"Создан из форка: {project.get('forkedFromId')}")
    if project.get("mirror"):
        lines.append("Это зеркало внешнего репозитория.")
    description = markdown_to_text(project.get("description"))
    lines.extend(["", "Описание:", description or "Описание не заполнено."])
    for label, key in (
        ("HTTPS-адрес репозитория", "httpTransportUrl"),
        ("SSH-адрес репозитория", "sshTransportUrl"),
    ):
        if project.get(key):
            lines.extend(["", f"{label}: {project[key]}"])
    return "\n".join(lines).rstrip()


def format_issue_label(issue: dict) -> str:
    local_id = issue.get("localId", "?")
    title = str(issue.get("title") or "Без названия").strip()
    status = status_title(issue.get("status"))
    return f"№{local_id}: {title}. {status}."


def _format_note(note: dict, number: int | None = None, heading: str = "Комментарий") -> str:
    lines = []
    title = f"{heading} {number}" if number is not None else heading
    author = _display_user(note.get("author")) or str(note.get("authorAlias") or "").strip() or "автор неизвестен"
    lines.append(f"--- {title} ---")
    lines.append(f"Автор: {author}")
    created = format_datetime(note.get("createdAt"))
    if created != "дата неизвестна":
        lines.append(f"Дата: {created}")
    message = note.get("message")
    if message is None:
        message = note.get("note")
    if message is None:
        message = note.get("rawMessage")
    text = html_to_text(message)
    lines.append(text or "Текст пуст.")
    return "\n".join(lines)


def format_issue_text(issue: dict, notes: list | tuple = (), notes_truncated: bool = False) -> str:
    local_id = issue.get("localId", "?")
    lines = [
        f"Задача №{local_id}: {issue.get('title') or 'Без названия'}",
        f"Состояние: {status_title(issue.get('status'))}",
    ]
    author = str(issue.get("userAlias") or "").strip()
    if not author and isinstance(issue.get("updatedBy"), dict):
        author = str(issue["updatedBy"].get("username") or "").strip()
    if author:
        lines.append(f"Автор: {author}")
    created = format_datetime(issue.get("createdAt"))
    updated = format_datetime(issue.get("updatedAt"))
    if created != "дата неизвестна":
        lines.append(f"Создана: {created}")
    if updated != "дата неизвестна":
        lines.append(f"Обновлена: {updated}")
    assignees = [_display_user(user) for user in (issue.get("assignedUsers") or []) if isinstance(user, dict)]
    assignees = [name for name in assignees if name]
    lines.append(f"Исполнители: {', '.join(assignees) if assignees else 'не назначены'}")
    labels = [str(label.get("title") or "").strip() for label in (issue.get("labels") or []) if isinstance(label, dict)]
    labels = [label for label in labels if label]
    lines.append(f"Метки: {', '.join(labels) if labels else 'нет'}")
    lines.extend(["", "Описание:", markdown_to_text(issue.get("description")) or "Описание не заполнено."])
    lines.extend(["", f"Комментарии ({len(notes)}):" if notes else "Комментариев нет."])
    for index, note in enumerate(notes, 1):
        if isinstance(note, dict):
            lines.extend(["", _format_note(note, index)])
    if notes_truncated:
        lines.extend(["", "Показаны не все комментарии: достигнут предел загрузки."])
    return "\n".join(lines).rstrip()


def format_commit_label(commit: dict) -> str:
    short_hash = str(commit.get("hash") or "")[:10] or "без хеша"
    summary = str(commit.get("shortMessage") or str(commit.get("message") or "").split("\n")[0]).strip()
    author = _display_user(commit.get("user")) or _author_name(commit.get("authorIdent")) or _author_name(commit.get("committerIdent"))
    date = format_date(commit.get("createdAt"), "")
    pieces = [f"{short_hash}: {summary or 'Сообщение не указано'}"]
    if author:
        pieces.append(author)
    if date:
        pieces.append(date)
    return ". ".join(pieces) + "."


def format_commit_text(commit: dict) -> str:
    lines = [
        f"Коммит: {commit.get('hash') or 'хеш неизвестен'}",
        "",
        str(commit.get("message") or commit.get("shortMessage") or "Сообщение не указано").strip(),
        "",
        f"Автор: {_author_name(commit.get('authorIdent')) or _display_user(commit.get('user')) or 'неизвестен'}",
        f"Коммит создан: {format_datetime(commit.get('createdAt'))}",
    ]
    committer = _author_name(commit.get("committerIdent"))
    if committer and committer != _author_name(commit.get("authorIdent")):
        lines.append(f"Коммит выполнил: {committer}")
    parents = commit.get("parentCommitIds")
    if isinstance(parents, list) and parents:
        lines.extend(["", "Родительские коммиты:", *[str(parent) for parent in parents]])
    verification = commit.get("verificationResult")
    if isinstance(verification, dict) and verification.get("verified") is True:
        lines.extend(["", "Подпись коммита проверена."])
    return "\n".join(lines).rstrip()


def format_mr_label(mr: dict) -> str:
    local_id = mr.get("localId", "?")
    title = str(mr.get("title") or "Без названия").strip()
    status = status_title(mr.get("status"))
    source = _branch_name(mr.get("sourceBranch"))
    target = _branch_name(mr.get("targetBranch"))
    return f"№{local_id}: {title}. {status}. Из ветки {source} в {target}."


def _discussion_text(discussion: dict, number: int) -> str:
    root = discussion.get("rootNote") if isinstance(discussion, dict) else None
    if not isinstance(root, dict):
        root = discussion if isinstance(discussion, dict) else {}
    resolved = root.get("resolved")
    if resolved is True:
        state = ", решено"
    elif resolved is False:
        state = ", открыто"
    else:
        state = ""
    lines = [f"--- Обсуждение {number}{state} ---"]
    author = _display_user(root.get("author")) or str(root.get("authorAlias") or "").strip() or "автор неизвестен"
    lines.append(f"Автор: {author}")
    created = format_datetime(root.get("createdAt"))
    if created != "дата неизвестна":
        lines.append(f"Дата: {created}")
    path = root.get("newPath") or root.get("oldPath")
    if path:
        line_number = root.get("newLine") or root.get("oldLine")
        position = f", строка {line_number}" if line_number is not None else ""
        lines.append(f"Файл: {path}{position}")
    lines.append(html_to_text(root.get("message") if root.get("message") is not None else root.get("rawMessage")) or "Текст пуст.")
    for index, reply in enumerate(discussion.get("replies") or [], 1):
        if not isinstance(reply, dict):
            continue
        lines.extend(["", f"Ответ {index}:"])
        reply_author = _display_user(reply.get("author")) or str(reply.get("authorAlias") or "").strip() or "автор неизвестен"
        lines.append(f"Автор: {reply_author}")
        reply_date = format_datetime(reply.get("createdAt"))
        if reply_date != "дата неизвестна":
            lines.append(f"Дата: {reply_date}")
        lines.append(html_to_text(reply.get("message") if reply.get("message") is not None else reply.get("rawMessage")) or "Текст пуст.")
    return "\n".join(lines)


def format_discussion_label(discussion: dict, number: int) -> str:
    """Short accessible label for choosing a discussion in a list."""
    root = discussion.get("rootNote") if isinstance(discussion, dict) else None
    if not isinstance(root, dict):
        root = discussion if isinstance(discussion, dict) else {}
    resolved = root.get("resolved")
    if resolved is True:
        state = ", закрыто"
    elif resolved is False:
        state = ", открыто"
    else:
        state = ""
    text = html_to_text(root.get("message") if root.get("message") is not None else root.get("rawMessage"))
    excerpt = " ".join(text.split())
    if len(excerpt) > 80:
        excerpt = excerpt[:77].rstrip(" .") + "…"
    else:
        excerpt = excerpt.rstrip(". ")
    author = _display_user(root.get("author")) or str(root.get("authorAlias") or "").strip() or "автор неизвестен"
    return f"Обсуждение {number}{state}: {excerpt or 'текст отсутствует'}. Автор: {author}."


def _change_text(blob: dict) -> str:
    path = blob.get("filePath") or blob.get("newPath") or blob.get("oldPath") or "путь неизвестен"
    change_type = str(blob.get("changeType") or "").upper()
    change_label = {
        "ADD": "новый файл",
        "ADDED": "новый файл",
        "DELETE": "файл удалён",
        "DELETED": "файл удалён",
        "MODIFY": "файл изменён",
        "MODIFIED": "файл изменён",
        "RENAME": "файл переименован",
        "RENAMED": "файл переименован",
    }.get(change_type, change_type or "изменён")
    added = _as_int(blob.get("addedLinesCount"))
    removed = _as_int(blob.get("removedLinesCount"))
    old_path = blob.get("oldPath")
    new_path = blob.get("newPath")
    renaming = f" Было: {old_path}." if change_label == "файл переименован" and old_path and old_path != new_path else ""
    lines = [f"Файл: {path} — {change_label}.{renaming} Добавлено строк: {added}. Удалено строк: {removed}."]
    if blob.get("isImg"):
        lines.append("Изображение; текстовый дифф недоступен.")
        return "\n".join(lines)
    if blob.get("isBinary"):
        lines.append("Двоичный файл; текстовый дифф недоступен.")
        return "\n".join(lines)
    source_lines = blob.get("lines") or []
    if not isinstance(source_lines, list) or not source_lines:
        if blob.get("isCollapsed") or blob.get("isLarge"):
            lines.append("Изменения файла не раскрыты сервером. Откройте запрос на GitFlic, чтобы посмотреть их полностью.")
        else:
            lines.append("Сервер не вернул строки изменений для этого файла.")
        return "\n".join(lines)
    for line in source_lines:
        if not isinstance(line, dict):
            continue
        body = unescape(str(line.get("body") or ""))
        operation = str(line.get("op") or "").lower()
        kind = str(line.get("type") or "").lower()
        if kind == "separator":
            lines.append("  " + body.strip())
        elif "remov" in operation or operation in ("delete", "del"):
            lines.append("Удалено: " + body)
        elif "add" in operation or operation in ("insert", "new"):
            lines.append("Добавлено: " + body)
        else:
            lines.append("Контекст: " + body)
    return "\n".join(lines)


def format_mr_text(
    mr: dict,
    discussions: list | tuple = (),
    changes: Any = None,
    discussions_truncated: bool = False,
    my_approval: bool | None = None,
) -> str:
    local_id = mr.get("localId", "?")
    lines = [
        f"Запрос на слияние №{local_id}: {mr.get('title') or 'Без названия'}",
        f"Состояние: {status_title(mr.get('status'))}",
    ]
    if my_approval is True:
        lines.append("Ваше одобрение: есть (по последнему ответу GitFlic).")
    elif my_approval is False:
        lines.append("Ваше одобрение: нет (по последнему ответу GitFlic).")
    author = _display_user(mr.get("createdBy"))
    if author:
        lines.append(f"Автор: {author}")
    source = _branch_name(mr.get("sourceBranch"))
    target = _branch_name(mr.get("targetBranch"))
    lines.append(f"Ветки: из {source} в {target}")
    source_project = _project_ref_from_object(mr.get("sourceProject"))
    target_project = _project_ref_from_object(mr.get("targetProject"))
    if source_project:
        lines.append(f"Проект-источник: {source_project}")
    if target_project:
        lines.append(f"Целевой проект: {target_project}")
    created = format_datetime(mr.get("createdAt"))
    updated = format_datetime(mr.get("updatedAt"))
    if created != "дата неизвестна":
        lines.append(f"Создан: {created}")
    if updated != "дата неизвестна":
        lines.append(f"Обновлён: {updated}")
    if mr.get("hasConflicts") is True or mr.get("hasLockConflicts") is True:
        lines.append("Есть конфликты, которые нужно разрешить.")
    elif mr.get("hasConflicts") is False:
        lines.append("Конфликтов нет.")
    reviewers = [_display_user(user) for user in (mr.get("reviewers") or []) if isinstance(user, dict)]
    reviewers = [name for name in reviewers if name]
    if reviewers:
        lines.append(f"Проверяющие: {', '.join(reviewers)}")
    assignees = [_display_user(user) for user in (mr.get("assignedUsers") or []) if isinstance(user, dict)]
    assignees = [name for name in assignees if name]
    if assignees:
        lines.append(f"Исполнители: {', '.join(assignees)}")
    labels = [str(label.get("title") or "").strip() for label in (mr.get("labels") or []) if isinstance(label, dict)]
    labels = [label for label in labels if label]
    lines.append(f"Метки: {', '.join(labels) if labels else 'нет'}")
    description = markdown_to_text(mr.get("description"))
    lines.extend(["", "Описание:", description or "Описание не заполнено.", ""])
    lines.append(f"Обсуждения ({len(discussions)}):" if discussions else "Обсуждений нет.")
    for index, discussion in enumerate(discussions, 1):
        if isinstance(discussion, dict):
            lines.extend(["", _discussion_text(discussion, index)])
    if discussions_truncated:
        lines.extend(["", "Показаны не все обсуждения: достигнут предел загрузки."])
    lines.extend(["", "Изменения в запросе:"])
    blobs = list(getattr(changes, "blobs", None) or [])
    changes_truncated = bool(getattr(changes, "truncated", False))
    if not blobs:
        lines.append("Изменённых файлов нет или сервер не вернул их список.")
    else:
        total_added = sum(_as_int(blob.get("addedLinesCount")) for blob in blobs if isinstance(blob, dict))
        total_removed = sum(_as_int(blob.get("removedLinesCount")) for blob in blobs if isinstance(blob, dict))
        lines.append(f"Файлов: {len(blobs)}. Добавлено строк: {total_added}. Удалено строк: {total_removed}.")
        if changes_truncated:
            lines.append("Показана только часть изменённых файлов: достигнут предел загрузки.")
        for blob in blobs:
            if not isinstance(blob, dict):
                continue
            lines.extend(["", _change_text(blob)])
    text = "\n".join(lines).rstrip()
    if len(text) > MAX_MR_TEXT_CHARS:
        text = text[:MAX_MR_TEXT_CHARS].rstrip() + "\n\n[Показана только начальная часть: текст слишком длинный. Полный запрос откройте на GitFlic.]"
    return text


_PIPELINE_STATUS_NAMES = {
    "CREATED": "Создан",
    "PENDING": "Ожидает",
    "WAITING_FOR_RESOURCE": "Ждёт исполнителя",
    "RUNNING": "Выполняется",
    "SUCCESS": "Успешно",
    "FAILED": "Ошибка",
    "CANCELED": "Отменён",
    "CANCELLED": "Отменён",
    "SKIPPED": "Пропущен",
    "MANUAL": "Ручной запуск",
    "WARNING": "Предупреждение",
}

_PIPELINE_SOURCE_NAMES = {
    "PUSH": "отправка коммитов",
    "TRIGGER": "триггер",
    "SCHEDULE": "расписание",
    "WEB": "веб-интерфейс",
    "API": "API",
    "PARENT_PIPELINE": "родительский конвейер",
    "MERGE_REQUEST_EVENT": "событие запроса на слияние",
}

_FAILURE_REASON_NAMES = {
    "CONFIG_ERROR": "ошибка конфигурации",
}


def format_pipeline_status(value: Any) -> str:
    if isinstance(value, dict):
        ident = str(value.get("id") or "").strip().upper()
        if ident in _PIPELINE_STATUS_NAMES:
            return _PIPELINE_STATUS_NAMES[ident]
        title = str(value.get("title") or "").strip()
        if title:
            return title
        value = ident
    text = str(value or "").strip()
    if not text:
        return "состояние неизвестно"
    return _PIPELINE_STATUS_NAMES.get(text.upper(), text)


def _format_duration(value: Any) -> str:
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return ""
    if seconds < 0:
        return ""
    total = int(round(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    parts = []
    if hours:
        parts.append(f"{hours} ч")
    if minutes:
        parts.append(f"{minutes} мин")
    if secs or not parts:
        parts.append(f"{secs} с")
    return " ".join(parts)


def format_release_label(release: dict) -> str:
    release = release if isinstance(release, dict) else {}
    title = str(release.get("title") or "Без названия").strip()
    tag = str(release.get("tagName") or "").strip()
    pieces = [f"Тег {tag}: {title}" if tag else f"Релиз: {title}"]
    if release.get("preRelease") is True:
        pieces.append("Предварительный релиз")
    elif release.get("preRelease") is False:
        pieces.append("Стабильный релиз")
    created = format_date(release.get("createdAt"), "")
    if created:
        pieces.append(f"Создан {created}")
    return ". ".join(pieces) + "."


def format_release_text(release: dict) -> str:
    release = release if isinstance(release, dict) else {}
    title = str(release.get("title") or "Без названия").strip()
    tag = str(release.get("tagName") or "").strip()
    lines = [f"Релиз: {title}", f"Тег: {tag or 'не указан'}"]
    if release.get("preRelease") is True:
        lines.append("Тип: предварительный релиз.")
    elif release.get("preRelease") is False:
        lines.append("Тип: стабильный релиз.")
    commit = str(release.get("commitId") or "").strip()
    if commit:
        lines.append(f"Коммит: {commit}")
    created = format_datetime(release.get("createdAt"))
    updated = format_datetime(release.get("updatedAt"))
    if created != "дата неизвестна":
        lines.append(f"Создан: {created}")
    if updated != "дата неизвестна":
        lines.append(f"Изменён: {updated}")
    description = markdown_to_text(release.get("description"))
    lines.extend(["", "Описание:", description or "Описание не заполнено.", ""])
    files = [
        item for item in (release.get("attachmentFiles") or []) if isinstance(item, dict)
    ]
    if not files:
        lines.append("Вложений нет.")
    else:
        lines.append(f"Вложений: {len(files)}.")
        for index, item in enumerate(files, 1):
            name = str(item.get("name") or "без имени").strip()
            size = format_size(item.get("size")) if item.get("size") is not None else "размер неизвестен"
            lines.append(f"{index}. {name}. Размер: {size}.")
            sha256 = str(item.get("hashSha256") or "").strip()
            if sha256:
                lines.append(f"   SHA-256: {sha256}")
    return "\n".join(lines).rstrip()


def format_pipeline_label(pipeline: dict) -> str:
    pipeline = pipeline if isinstance(pipeline, dict) else {}
    local_id = pipeline.get("localId", "?")
    status = format_pipeline_status(pipeline.get("status"))
    ref = str(pipeline.get("ref") or "не указана").strip()
    pieces = [f"Конвейер №{local_id}: {status}. Ветка или тег: {ref}."]
    failure = str(pipeline.get("failureReason") or "").strip()
    if failure:
        pieces.append(f"Причина: {_FAILURE_REASON_NAMES.get(failure.upper(), failure)}.")
    created = format_date(pipeline.get("createdAt"), "")
    if created:
        pieces.append(f"Создан {created}.")
    return " ".join(pieces)


def format_pipeline_text(pipeline: dict) -> str:
    pipeline = pipeline if isinstance(pipeline, dict) else {}
    local_id = pipeline.get("localId", "?")
    lines = [
        f"Конвейер №{local_id}",
        f"Статус: {format_pipeline_status(pipeline.get('status'))}",
    ]
    failure = str(pipeline.get("failureReason") or "").strip()
    if failure:
        lines.append(f"Причина: {_FAILURE_REASON_NAMES.get(failure.upper(), failure)}.")
    lines.append(f"Ветка или тег: {str(pipeline.get('ref') or 'не указана').strip()}")
    commit = str(pipeline.get("commitId") or "").strip()
    if commit:
        lines.append(f"Коммит: {commit}")
    source = str(pipeline.get("source") or "").strip()
    if source:
        lines.append(f"Источник запуска: {_PIPELINE_SOURCE_NAMES.get(source.upper(), source)}.")
    for label, key in (("Создан", "createdAt"), ("Начат", "startedAt"), ("Завершён", "finishedAt")):
        value = format_datetime(pipeline.get(key))
        if value != "дата неизвестна":
            lines.append(f"{label}: {value}.")
    duration = _format_duration(pipeline.get("duration"))
    if duration:
        lines.append(f"Длительность: {duration}.")
    lines.append("Журналы задач доступны на сайте GitFlic: API GitFlic не отдаёт их текст.")
    return "\n".join(lines).rstrip()


def format_job_label(job: dict) -> str:
    job = job if isinstance(job, dict) else {}
    local_id = job.get("localId", "?")
    name = str(job.get("name") or "Без названия").strip()
    parts = [f"Задача №{local_id}: {name}."]
    stage = str(job.get("stageName") or "").strip()
    if stage:
        parts.append(f"Стадия: {stage}.")
    parts.append(f"{format_pipeline_status(job.get('status'))}.")
    return " ".join(parts)


def format_job_text(job: dict) -> str:
    job = job if isinstance(job, dict) else {}
    local_id = job.get("localId", "?")
    name = str(job.get("name") or "Без названия").strip()
    lines = [
        f"Задача №{local_id}: {name}",
        f"Статус: {format_pipeline_status(job.get('status'))}",
        f"Стадия: {str(job.get('stageName') or 'не указана').strip()}",
        f"Ветка или тег: {str(job.get('ref') or 'не указана').strip()}",
    ]
    pipeline_local_id = job.get("pipelineLocalId")
    if pipeline_local_id is not None:
        lines.append(f"Конвейер: №{pipeline_local_id}")
    for label, key in (("Начата", "startedAt"), ("Завершена", "finishedAt")):
        value = format_datetime(job.get(key))
        if value != "дата неизвестна":
            lines.append(f"{label}: {value}.")
    expires = format_datetime(job.get("artifactsExpireAt"))
    if expires != "дата неизвестна":
        lines.append(f"Артефакты хранятся до: {expires}.")
    lines.append("Журнал выполнения API GitFlic не передаёт. Откройте задачу в браузере.")
    return "\n".join(lines).rstrip()


def is_probably_binary_path(path: str) -> bool:
    name = str(path or "").rsplit("/", 1)[-1]
    if "." not in name or name.startswith("."):
        return False
    return ("." + name.rsplit(".", 1)[-1]).lower() in _BINARY_EXTENSIONS


def _as_int(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


@dataclass
class DecodedFile:
    text: str
    encoding: str
    binary: bool


def decode_file_bytes(data: bytes) -> DecodedFile:
    """Decode GitFlic blob bytes and avoid presenting binaries as readable text."""
    data = bytes(data or b"")
    if data.startswith(b"\xef\xbb\xbf"):
        return DecodedFile(data.decode("utf-8-sig", errors="replace"), "UTF-8 с BOM", False)
    if data.startswith((b"\xff\xfe\x00\x00", b"\x00\x00\xfe\xff")):
        return DecodedFile(data.decode("utf-32", errors="replace"), "UTF-32", False)
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return DecodedFile(data.decode("utf-16", errors="replace"), "UTF-16", False)
    sample = data[:8192]
    if b"\x00" in sample:
        return DecodedFile("", "", True)
    controls = sum(1 for byte in sample if byte < 32 and byte not in (9, 10, 12, 13, 27))
    if sample and controls / len(sample) > 0.05:
        return DecodedFile("", "", True)
    try:
        return DecodedFile(data.decode("utf-8-sig"), "UTF-8", False)
    except UnicodeDecodeError:
        # A capped read may end in the middle of a multi-byte character.
        for trim in range(1, 4):
            if trim < len(data):
                try:
                    return DecodedFile(data[:-trim].decode("utf-8-sig"), "UTF-8", False)
                except UnicodeDecodeError:
                    pass
    try:
        return DecodedFile(data.decode("cp1251"), "Windows-1251", False)
    except UnicodeDecodeError:
        return DecodedFile(data.decode("utf-8", errors="replace"), "UTF-8 с заменёнными символами", False)
