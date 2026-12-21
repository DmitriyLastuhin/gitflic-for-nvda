# GitFlic for NVDA — merge requests, changes and discussions (read + comments).

"""Accessible merge-request list and detailed read-only diff view."""

from __future__ import annotations

import ui

from .api import ApiError, merge_request_web_url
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
    show_modal,
)
from .formatting import format_mr_label, format_mr_text
from .issues import submit_mutation
from .projects import report_ui_error


MR_STATUS_FILTERS = [
    ("Все состояния", None),
    ("Открытые", "OPENED"),
    ("Слитые", "MERGED"),
    ("Закрытые", "CLOSED"),
    ("Отменённые", "CANCELED"),
]


class MergeRequestDialog(TextViewDialog):
    def __init__(self, parent, full_name: str, local_id: int | str):
        self.full_name = full_name
        self.local_id = local_id
        self.mr: dict | None = None
        self._busy = False
        self.changed = False
        buttons = [
            ("Добавить комментарий", self.add_comment),
            ("Слить запрос", self.merge_request),
            ("Закрыть запрос", self.close_request),
            ("Открыть в браузере", self.open_in_browser),
            ("Копировать ссылку", self.copy_link),
            ("Обновить", lambda dialog: self.load()),
        ]
        super().__init__(
            parent,
            f"Запрос на слияние №{local_id}",
            "Загрузка запроса на слияние…",
            buttons,
            label=f"Запрос на слияние №{local_id} проекта {full_name}:",
            size=(820, 620),
        )
        self._merge_button = self.button("Слить запрос")
        self._close_button = self.button("Закрыть запрос")
        if self._merge_button is not None:
            self._merge_button.Disable()
        if self._close_button is not None:
            self._close_button.Disable()
        self.load()

    def load(self) -> None:
        if not self.alive:
            return
        ui.message("Загружаю запрос на слияние и его изменения…")
        self.text.SetValue("Загрузка запроса на слияние…")

        def work():
            client = get_client()
            mr = client.merge_request(self.full_name, self.local_id)
            problems = []
            discussions = []
            discussions_truncated = False
            changes = None
            try:
                discussions, discussions_truncated = client.merge_request_discussions_all(
                    self.full_name, self.local_id
                )
            except ApiError as error:
                problems.append("Не удалось загрузить обсуждения: " + str(error))
            try:
                changes = client.merge_request_changes_all(self.full_name, self.local_id)
                changes = client.expand_merge_request_changes(
                    self.full_name,
                    self.local_id,
                    changes,
                    merge_request=mr,
                    max_expand=40,
                )
            except ApiError as error:
                problems.append("Не удалось загрузить изменения: " + str(error))
            return mr, discussions, discussions_truncated, changes, problems

        def done(outcome: Outcome):
            if not self.alive:
                return
            if not outcome.ok:
                message = "Не удалось загрузить запрос на слияние. " + str(outcome.error)
                self.set_text(message)
                ui.message(message)
                return
            mr, discussions, discussions_truncated, changes, problems = outcome.value
            self.mr = mr
            is_open = str((mr.get("status") or {}).get("id") or "").upper() == "OPENED"
            if self._merge_button is not None:
                self._merge_button.Enable(is_open)
            if self._close_button is not None:
                self._close_button.Enable(is_open)
            text = format_mr_text(mr, discussions, changes, discussions_truncated)
            if problems:
                text += "\n\nПримечания:\n" + "\n".join(problems)
            self.set_text(text)
            title = str(mr.get("title") or "").strip()
            if title:
                self.SetTitle(f"Запрос на слияние №{self.local_id}: {title}")
            file_count = len(getattr(changes, "blobs", []) or [])
            ui.message(f"Запрос на слияние №{self.local_id} загружен. Изменённых файлов: {file_count}.")

        self.run(work, done)

    def _ready(self) -> bool:
        if self.mr is None:
            ui.message("Запрос на слияние ещё не загружен. Дождитесь окончания загрузки.")
            return False
        return True

    def add_comment(self, dialog=None):
        if not self._ready():
            return
        values = ask_form(
            self,
            f"Комментарий к запросу на слияние №{self.local_id}",
            [("Текст комментария:", "text", True, "", True)],
            ok_label="Отправить комментарий",
            intro="Комментарий будет добавлен в общее обсуждение запроса на слияние.",
        )
        if values is None:
            self.text.SetFocus()
            return
        comment_text = values["text"].strip()

        def work():
            return get_client().add_merge_request_comment(self.full_name, self.local_id, comment_text)

        def success(result):
            self.changed = True
            ui.message("Комментарий добавлен.")
            self.load()

        submit_mutation(
            self,
            work,
            success,
            "Не удалось добавить комментарий",
            "Отправляю комментарий…",
        )

    def merge_request(self, dialog=None):
        if not self._ready():
            return
        status = str((self.mr.get("status") or {}).get("id") or "").upper()
        if status != "OPENED":
            ui.message("Этот запрос уже не открыт, поэтому слить его нельзя.")
            return
        if not self.mr.get("canMerge"):
            ui.message(
                "GitFlic сейчас не разрешает слить этот запрос. Возможно, нужны одобрения, "
                "есть конфликты или не завершены проверки."
            )
            return
        source = str((self.mr.get("sourceBranch") or {}).get("id") or "неизвестно")
        target = str((self.mr.get("targetBranch") or {}).get("id") or "неизвестно")
        title = str(self.mr.get("title") or "")
        question = (
            f"Слить запрос №{self.local_id} «{title}» из ветки {source} в ветку {target}? "
            "Ветка назначения изменится. Это действие нельзя отменить средствами дополнения."
        )
        if not confirm(self, question, "Слияние запроса", warning=True, default_no=True):
            self.text.SetFocus()
            return

        def work():
            return get_client().merge_merge_request(self.full_name, self.local_id)

        def success(result):
            self.changed = True
            ui.message(f"Запрос на слияние №{self.local_id} слит.")
            self.load()

        submit_mutation(
            self,
            work,
            success,
            "Не удалось слить запрос на слияние",
            "Выполняю слияние…",
        )

    def close_request(self, dialog=None):
        if not self._ready():
            return
        status = str((self.mr.get("status") or {}).get("id") or "").upper()
        if status != "OPENED":
            ui.message("Этот запрос уже не открыт.")
            return
        title = str(self.mr.get("title") or "")
        if not confirm(
            self,
            f"Закрыть запрос на слияние №{self.local_id} «{title}» без слияния?",
            "Закрытие запроса",
            warning=True,
            default_no=True,
        ):
            self.text.SetFocus()
            return

        def work():
            return get_client().close_merge_request(self.full_name, self.local_id)

        def success(result):
            self.changed = True
            ui.message(f"Запрос на слияние №{self.local_id} закрыт.")
            self.load()

        submit_mutation(
            self,
            work,
            success,
            "Не удалось закрыть запрос на слияние",
            "Закрываю запрос на слияние…",
        )

    def open_in_browser(self, dialog=None):
        open_url(merge_request_web_url(self.full_name, self.local_id))

    def copy_link(self, dialog=None):
        copy_to_clipboard(
            merge_request_web_url(self.full_name, self.local_id),
            "Ссылка на запрос на слияние скопирована.",
        )


def show_merge_request(parent, full_name: str, local_id: int | str) -> None:
    show_modal(MergeRequestDialog(parent, full_name, local_id))


class MergeRequestsDialog(PagedListDialog):
    def __init__(self, parent, full_name: str):
        self.full_name = full_name
        page_size = items_per_page()
        labels = [label for label, _status in MR_STATUS_FILTERS]

        def fetch(page, selections):
            index = selections[0] if selections else 0
            if index < 0 or index >= len(MR_STATUS_FILTERS):
                index = 0
            return get_client().merge_requests(
                full_name,
                status=MR_STATUS_FILTERS[index][1],
                page=page - 1,
                size=page_size,
            )

        actions = [("Открыть", self._open)]
        super().__init__(
            parent,
            f"Запросы на слияние GitFlic — {full_name}",
            fetch,
            format_mr_label,
            actions,
            empty="Запросов на слияние с выбранным состоянием нет.",
            choices=[("Состояние:", labels)],
            info=(
                f"Запросы на слияние проекта {full_name}. Enter открывает описание, обсуждения и изменения. "
                "Фильтр состояния загружает данные заново."
            ),
        )

    def _open(self, dialog, item):
        request = MergeRequestDialog(self, self.full_name, item.get("localId", "?"))
        show_modal(request)
        if request.changed and self.alive:
            self.reload()
