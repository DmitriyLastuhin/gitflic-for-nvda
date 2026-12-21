# GitFlic for NVDA — project issues and comments.

"""Accessible issue list and issue viewer/editor."""

from __future__ import annotations

import ui

from .api import GitFlicClient, issue_web_url
from .core import (
    Outcome,
    PagedListDialog,
    TextViewDialog,
    ask_form,
    confirm,
    copy_to_clipboard,
    get_client,
    items_per_page,
    open_url,
    run_async,
    show_modal,
)
from .formatting import format_issue_label, format_issue_text
from .projects import report_ui_error


ISSUE_STATUS_FILTERS = [
    ("Все состояния", None),
    ("Открытые", "OPEN"),
    ("В работе", "IN_PROGRESS"),
    ("Закрытые", "CLOSED"),
    ("Завершённые", "COMPLETED"),
]


def submit_mutation(owner, work, on_success, error_title: str, pending: str = "Отправляю изменения в GitFlic…") -> None:
    """Run a write once for this dialog and deliver its result on the GUI thread."""
    if getattr(owner, "_busy", False):
        ui.message("Предыдущее действие ещё выполняется. Подождите.")
        return
    owner._busy = True
    ui.message(pending)

    def done(outcome: Outcome):
        owner._busy = False
        if not getattr(owner, "alive", False):
            return
        if not outcome.ok:
            report_ui_error(owner, error_title, str(outcome.error))
            return
        on_success(outcome.value)

    run_async(work, done)


def create_issue_flow(parent, full_name: str, on_done=None) -> None:
    values = ask_form(
        parent,
        "Новая задача GitFlic",
        [
            ("Название задачи:", "title", False, "", True),
            ("Описание задачи:", "description", True, "", True),
        ],
        ok_label="Создать задачу",
        intro=f"Новая задача в проекте {full_name}. Оба поля обязательны.",
    )
    if values is None:
        return
    title = values["title"].strip()
    description = values["description"]

    def work():
        return get_client().create_issue(full_name, title, description)

    def success(issue):
        number = issue.get("localId", "?") if isinstance(issue, dict) else "?"
        ui.message(f"Задача №{number} создана.")
        if on_done is not None:
            on_done()

    submit_mutation(parent, work, success, "Не удалось создать задачу", "Создаю задачу…")


class IssueDialog(TextViewDialog):
    def __init__(self, parent, full_name: str, local_id: int | str):
        self.full_name = full_name
        self.local_id = local_id
        self.issue: dict | None = None
        self.notes: list = []
        self._busy = False
        self.changed = False
        buttons = [
            ("Добавить комментарий", self.add_comment),
            ("Изменить заголовок и описание", self.edit_issue),
            ("Закрыть задачу", self.close_issue),
            ("Переоткрыть задачу", self.reopen_issue),
            ("Открыть в браузере", self.open_in_browser),
            ("Копировать ссылку", self.copy_link),
            ("Обновить", lambda dialog: self.load()),
        ]
        super().__init__(
            parent,
            f"Задача №{local_id}",
            "Загрузка задачи…",
            buttons,
            label=f"Задача №{local_id} проекта {full_name}:",
        )
        self.load()

    def load(self) -> None:
        if not self.alive:
            return
        ui.message("Загружаю задачу…")
        self.text.SetValue("Загрузка задачи…")

        def work():
            client = get_client()
            issue = client.issue(self.full_name, self.local_id)
            notes, truncated = client.issue_notes_all(self.full_name, self.local_id)
            return issue, notes, truncated

        def done(outcome: Outcome):
            if not self.alive:
                return
            if not outcome.ok:
                message = "Не удалось загрузить задачу. " + str(outcome.error)
                self.set_text(message)
                ui.message(message)
                return
            issue, notes, truncated = outcome.value
            self.issue = issue
            self.notes = notes
            text = format_issue_text(issue, notes, notes_truncated=truncated)
            self.set_text(text)
            title = str(issue.get("title") or "").strip()
            if title:
                self.SetTitle(f"Задача №{self.local_id}: {title}")
            ui.message(f"Задача №{self.local_id} загружена. Комментариев: {len(notes)}.")

        self.run(work, done)

    def _ready(self) -> bool:
        if self.issue is None:
            ui.message("Задача ещё не загружена. Дождитесь окончания загрузки.")
            return False
        return True

    def add_comment(self, dialog=None):
        if not self._ready():
            return
        values = ask_form(
            self,
            f"Комментарий к задаче №{self.local_id}",
            [("Текст комментария:", "text", True, "", True)],
            ok_label="Отправить комментарий",
            intro="Комментарий будет виден участникам проекта.",
        )
        if values is None:
            self.text.SetFocus()
            return
        comment_text = values["text"].strip()

        def work():
            return get_client().add_issue_comment(self.full_name, self.local_id, comment_text)

        def success(result):
            self.changed = True
            ui.message("Комментарий добавлен.")
            self.load()

        submit_mutation(self, work, success, "Не удалось добавить комментарий", "Отправляю комментарий…")

    def edit_issue(self, dialog=None):
        if not self._ready():
            return
        current_title = str(self.issue.get("title") or "")
        current_description = str(self.issue.get("description") or "")
        values = ask_form(
            self,
            f"Изменить задачу №{self.local_id}",
            [
                ("Заголовок задачи:", "title", False, current_title, True),
                ("Описание задачи:", "description", True, current_description, False),
            ],
            ok_label="Сохранить изменения",
            intro="Будут изменены только заголовок и описание. Состояние, исполнители и метки сохранятся.",
        )
        if values is None:
            self.text.SetFocus()
            return
        title = values["title"].strip()
        description = values["description"]

        def work():
            return get_client().edit_issue(self.full_name, self.local_id, title=title, description=description)

        def success(result):
            self.changed = True
            ui.message("Задача сохранена.")
            self.load()

        submit_mutation(self, work, success, "Не удалось изменить задачу", "Сохраняю задачу…")

    def _change_status(self, target: str, question: str, done_message: str, error_title: str):
        if not self._ready():
            return
        if not confirm(self, question, f"Задача №{self.local_id}"):
            self.text.SetFocus()
            return

        def work():
            return get_client().edit_issue(self.full_name, self.local_id, status=target)

        def success(result):
            self.changed = True
            ui.message(done_message)
            self.load()

        submit_mutation(self, work, success, error_title, "Изменяю состояние задачи…")

    def close_issue(self, dialog=None):
        if not self._ready():
            return
        status = str((self.issue.get("status") or {}).get("id") or "")
        if status == "CLOSED":
            ui.message("Задача уже закрыта.")
            return
        self._change_status(
            "CLOSED",
            f"Закрыть задачу №{self.local_id} «{self.issue.get('title') or ''}»?",
            "Задача закрыта.",
            "Не удалось закрыть задачу",
        )

    def reopen_issue(self, dialog=None):
        if not self._ready():
            return
        status = str((self.issue.get("status") or {}).get("id") or "")
        if status in ("OPEN", "IN_PROGRESS"):
            ui.message("Задача уже открыта.")
            return
        self._change_status(
            "OPEN",
            f"Переоткрыть задачу №{self.local_id} «{self.issue.get('title') or ''}»?",
            "Задача переоткрыта.",
            "Не удалось переоткрыть задачу",
        )

    def open_in_browser(self, dialog=None):
        open_url(issue_web_url(self.full_name, self.local_id))

    def copy_link(self, dialog=None):
        copy_to_clipboard(issue_web_url(self.full_name, self.local_id), "Ссылка на задачу скопирована.")


def show_issue(parent, full_name: str, local_id: int | str) -> None:
    show_modal(IssueDialog(parent, full_name, local_id))


class IssuesDialog(PagedListDialog):
    def __init__(self, parent, full_name: str):
        self.full_name = full_name
        self._busy = False
        page_size = items_per_page()
        labels = [label for label, _status in ISSUE_STATUS_FILTERS]

        def fetch(page, selections):
            index = selections[0] if selections else 0
            if index < 0 or index >= len(ISSUE_STATUS_FILTERS):
                index = 0
            return get_client().issues(
                full_name,
                status=ISSUE_STATUS_FILTERS[index][1],
                page=page - 1,
                size=page_size,
            )

        actions = [
            ("Открыть", self._open),
            ("Новая задача", self._new, False),
        ]
        super().__init__(
            parent,
            f"Задачи GitFlic — {full_name}",
            fetch,
            format_issue_label,
            actions,
            empty="Задач с выбранным состоянием нет.",
            choices=[("Состояние:", labels)],
            info=f"Задачи проекта {full_name}. Enter открывает задачу. Фильтр состояния загружает данные заново.",
        )

    def _open(self, dialog, item):
        issue_dialog = IssueDialog(self, self.full_name, item.get("localId", "?"))
        show_modal(issue_dialog)
        if issue_dialog.changed and self.alive:
            self.reload()

    def _new(self, dialog, item):
        create_issue_flow(self, self.full_name, on_done=self.reload if self.alive else None)
