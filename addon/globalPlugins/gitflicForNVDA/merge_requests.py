# GitFlic for NVDA — merge requests, changes and discussions (read + comments).

"""Accessible merge-request list and detailed read-only diff view."""

from __future__ import annotations

import ui

from .api import ApiError, merge_request_web_url
from .core import (
    Outcome,
    PagedListDialog,
    TextViewDialog,
    ask_choice,
    ask_form,
    confirm,
    copy_to_clipboard,
    get_client,
    items_per_page,
    open_url,
    show_modal,
)
from .formatting import format_discussion_label, format_mr_label, format_mr_text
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
        self.discussions: list = []
        self._busy = False
        self._my_approval: bool | None = None
        self.changed = False
        buttons = [
            ("Добавить комментарий", self.add_comment),
            ("Ответить в обсуждении", self.reply_in_discussion),
            ("Закрыть обсуждение", self.resolve_discussion),
            ("Одобрить или снять одобрение", self.toggle_approval),
            ("Изменить заголовок и описание", self.edit_request),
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
        self._approve_button = self.button("Одобрить или снять одобрение")
        self._edit_button = self.button("Изменить заголовок и описание")
        for button in (self._merge_button, self._close_button, self._approve_button, self._edit_button):
            if button is not None:
                button.Disable()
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
            self.discussions = discussions
            is_open = str((mr.get("status") or {}).get("id") or "").upper() == "OPENED"
            if self._merge_button is not None:
                self._merge_button.Enable(is_open)
            if self._close_button is not None:
                self._close_button.Enable(is_open)
            if self._approve_button is not None:
                self._approve_button.Enable(is_open)
            if self._edit_button is not None:
                self._edit_button.Enable(True)
            text = format_mr_text(
                mr,
                discussions,
                changes,
                discussions_truncated,
                my_approval=self._my_approval,
            )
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

    def _discussion_entries(self, unresolved_only: bool = False) -> list[tuple[str, str]]:
        entries: list[tuple[str, str]] = []
        for number, discussion in enumerate(self.discussions, 1):
            root = discussion.get("rootNote") if isinstance(discussion, dict) else None
            if not isinstance(root, dict):
                root = discussion if isinstance(discussion, dict) else {}
            if unresolved_only and root.get("resolved") is True:
                continue
            uuid = str(root.get("uuid") or "").strip()
            if not uuid:
                continue
            entries.append((uuid, format_discussion_label(discussion, number)))
        return entries

    def _choose_discussion(self, entries: list[tuple[str, str]], title: str):
        labels = [label for _uuid, label in entries]
        if len(entries) == 1:
            return entries[0]
        selected = ask_choice(self, title, "Выберите обсуждение:", labels, 0)
        if selected is None:
            self.text.SetFocus()
            return None
        return entries[selected]

    def reply_in_discussion(self, dialog=None):
        if not self._ready():
            return
        entries = self._discussion_entries()
        if not entries:
            ui.message("В запросе нет обсуждений для ответа.")
            return
        chosen = self._choose_discussion(entries, "Ответить в обсуждении")
        if chosen is None:
            return
        discussion_uuid, label = chosen
        values = ask_form(
            self,
            f"Ответ в обсуждении — запрос №{self.local_id}",
            [("Текст ответа:", "text", True, "", True)],
            ok_label="Отправить ответ",
            intro=f"Ответ будет добавлен в обсуждение. {label}",
        )
        if values is None:
            self.text.SetFocus()
            return
        answer = values["text"].strip()

        def work():
            return get_client().reply_to_merge_request_discussion(
                self.full_name, self.local_id, discussion_uuid, answer
            )

        def success(result):
            self.changed = True
            ui.message("Ответ добавлен.")
            self.load()

        submit_mutation(
            self,
            work,
            success,
            "Не удалось ответить в обсуждении",
            "Отправляю ответ…",
        )

    def resolve_discussion(self, dialog=None):
        if not self._ready():
            return
        entries = self._discussion_entries(unresolved_only=True)
        if not entries:
            ui.message("Открытых обсуждений нет.")
            return
        chosen = self._choose_discussion(entries, "Закрыть обсуждение")
        if chosen is None:
            return
        discussion_uuid, label = chosen
        if not confirm(
            self,
            f"Закрыть обсуждение и пометить его решённым? {label}",
            "Закрытие обсуждения",
            warning=True,
            default_no=True,
        ):
            self.text.SetFocus()
            return

        def work():
            return get_client().resolve_merge_request_discussion(
                self.full_name, self.local_id, discussion_uuid
            )

        def success(result):
            self.changed = True
            ui.message("Обсуждение закрыто.")
            self.load()

        submit_mutation(
            self,
            work,
            success,
            "Не удалось закрыть обсуждение",
            "Закрываю обсуждение…",
        )

    def toggle_approval(self, dialog=None):
        if not self._ready():
            return
        status = str((self.mr.get("status") or {}).get("id") or "").upper()
        if status != "OPENED":
            ui.message("Одобрить или снять одобрение можно только у открытого запроса.")
            return
        title = str(self.mr.get("title") or "")
        question = (
            f"Переключить ваше одобрение запроса №{self.local_id} «{title}»? "
            "GitFlic не сообщает, стоит ли уже ваше одобрение. Если оно стоит, "
            "оно будет снято; если нет — запрос будет одобрен."
        )
        if not confirm(
            self,
            question,
            "Одобрение запроса",
            default_no=True,
        ):
            self.text.SetFocus()
            return

        def work():
            return get_client().toggle_merge_request_approval(self.full_name, self.local_id)

        def success(approved: bool):
            self._my_approval = approved
            self.changed = True
            if approved:
                ui.message(f"Запрос на слияние №{self.local_id} одобрен.")
            else:
                ui.message(f"Одобрение запроса на слияние №{self.local_id} снято.")
            self.load()

        submit_mutation(
            self,
            work,
            success,
            "Не удалось изменить одобрение запроса",
            "Изменяю ваше одобрение запроса…",
        )

    def edit_request(self, dialog=None):
        if not self._ready():
            return
        current_title = str(self.mr.get("title") or "")
        current_description = str(self.mr.get("description") or "")
        values = ask_form(
            self,
            f"Изменить запрос на слияние №{self.local_id}",
            [
                ("Заголовок запроса:", "title", False, current_title, True),
                ("Описание запроса:", "description", True, current_description, False),
            ],
            ok_label="Сохранить изменения",
            intro="Будут изменены только заголовок и описание. Ветки, состояние и остальные поля сохранятся.",
        )
        if values is None:
            self.text.SetFocus()
            return
        title = values["title"].strip()
        description = values["description"]
        if title == current_title and description == current_description:
            ui.message("Заголовок и описание не изменились.")
            self.text.SetFocus()
            return

        def work():
            return get_client().edit_merge_request(
                self.full_name,
                self.local_id,
                title=title,
                description=description,
            )

        def success(result):
            self.changed = True
            ui.message("Запрос на слияние сохранён.")
            self.load()

        submit_mutation(
            self,
            work,
            success,
            "Не удалось изменить запрос на слияние",
            "Сохраняю запрос на слияние…",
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
        self._busy = False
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

        actions = [("Открыть", self._open), ("Новый запрос", self._new, False)]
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

    def _new(self, dialog, item):
        if self._busy:
            ui.message("Предыдущее действие ещё выполняется. Подождите.")
            return
        self._busy = True
        ui.message("Загружаю ветки для нового запроса…")

        def work():
            client = get_client()
            project = client.project(self.full_name)
            branches = client.branches_all(self.full_name)
            return project, branches

        def done(outcome: Outcome):
            self._busy = False
            if not outcome.ok:
                report_ui_error(self, "Не удалось подготовить новый запрос", str(outcome.error))
                return
            project, branches = outcome.value
            self._new_with_branches(project, branches)

        self.run(work, done)

    def _new_with_branches(self, project, branches) -> None:
        names: list[str] = []
        default_branch = ""
        for branch in branches or []:
            if isinstance(branch, dict):
                name = str(branch.get("name") or branch.get("title") or "").strip()
                if branch.get("default"):
                    default_branch = name
            else:
                name = str(branch or "").strip()
            if name and name not in names:
                names.append(name)
        if not default_branch and isinstance(project, dict):
            default_branch = str(project.get("defaultBranch") or "").strip()
        if default_branch not in names:
            default_branch = names[0] if names else ""
        if len(names) < 2:
            ui.message(
                "В проекте меньше двух веток. Сначала создайте ветку с изменениями, "
                "затем повторите."
            )
            return
        target_index = names.index(default_branch)
        source_index = next(index for index in range(len(names)) if index != target_index)
        title_value = ""
        description_value = ""
        while True:
            values = ask_form(
                self,
                f"Новый запрос на слияние — {self.full_name}",
                [
                    ("Название запроса:", "title", False, title_value, True),
                    ("Описание запроса:", "description", True, description_value, False),
                ],
                choices=[
                    ("Исходная ветка:", "source", names, source_index),
                    ("Целевая ветка:", "target", names, target_index),
                ],
                ok_label="Создать запрос",
                intro=(
                    f"Новый запрос на слияние в проекте {self.full_name}. "
                    "Выберите ветку с изменениями и ветку, в которую их нужно слить."
                ),
            )
            if values is None:
                self.listbox.SetFocus()
                return
            source = names[values["source"]]
            target = names[values["target"]]
            if source != target:
                break
            ui.message("Исходная и целевая ветки должны различаться. Выберите другие ветки.")
            title_value = values["title"]
            description_value = values["description"]
        title = values["title"].strip()
        description = values["description"]

        def work():
            return get_client().create_merge_request(
                self.full_name,
                title,
                description,
                source,
                target,
            )

        def success(result):
            number = result.get("localId", "?") if isinstance(result, dict) else "?"
            ui.message(f"Запрос на слияние №{number} создан.")
            if self._choice_controls:
                self._choice_controls[0].SetSelection(0)
            self.load(1)

        submit_mutation(
            self,
            work,
            success,
            "Не удалось создать запрос на слияние",
            "Создаю запрос на слияние…",
        )
