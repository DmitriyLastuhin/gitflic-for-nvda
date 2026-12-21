# GitFlic for NVDA — projects, repository files and commits.

"""Accessible windows for projects, branches, files and commits."""

from __future__ import annotations

import os
import wx
import ui
from logHandler import log

from .api import (
    ApiError,
    GitFlicClient,
    issue_web_url,
    merge_request_web_url,
    project_web_url,
)
from .core import (
    Outcome,
    PagedListDialog,
    TextViewDialog,
    ask_choice,
    confirm,
    copy_to_clipboard,
    downloads_dir,
    get_client,
    get_clipboard_text,
    get_pref,
    inform,
    items_per_page,
    open_url,
    prompt_text,
    require_token,
    run_async,
    safe_filename,
    say,
    show_modal,
    unique_path,
)
from .formatting import (
    decode_file_bytes,
    format_commit_label,
    format_commit_text,
    format_project_list_label,
    format_project_text,
    format_size,
    is_probably_binary_path,
)
from .api import parse_project_ref


MAX_TEXT_BYTES = 1024 * 1024


def project_full_name(project: dict) -> str:
    owner = ""
    if isinstance(project.get("owner"), dict):
        owner = str(project["owner"].get("alias") or "")
    alias = str(project.get("alias") or "")
    if not owner or not alias:
        raise ValueError("В ответе GitFlic нет владельца или имени проекта.")
    return f"{owner}/{alias}"


def report_ui_error(parent, title: str, message: str) -> None:
    """Speak and show a non-blocking-to-workers error on the GUI thread."""
    ui.message(message)
    try:
        wx.MessageBox(message, title, wx.OK | wx.ICON_ERROR,
                      parent if parent is not None and getattr(parent, "alive", True) else None)
    except Exception:
        log.debugWarning("GitFlic for NVDA: could not show error dialog", exc_info=True)


def show_my_projects(parent) -> None:
    if not require_token(parent):
        return
    show_projects(parent, "my", title="Мои проекты GitFlic")


def search_public_projects(parent) -> None:
    if not require_token(parent):
        return
    clip = get_clipboard_text().strip()
    start = clip if clip and len(clip) < 200 and "\n" not in clip else ""
    query = prompt_text(
        parent,
        "Поиск публичных проектов GitFlic",
        "Название или часть названия проекта (можно оставить пустым, чтобы показать все):",
        start,
    )
    if query is None:
        return
    query = query.strip()
    title = f"Поиск проектов: {query}" if query else "Публичные проекты GitFlic"
    show_projects(parent, "public", query, title=title)


def show_projects(parent, scope: str, query: str = "", title: str | None = None) -> None:
    page_size = items_per_page()
    scope_title = title or ("Мои проекты GitFlic" if scope == "my" else "Публичные проекты GitFlic")
    info = "Выберите проект и нажмите Enter, чтобы открыть его файлы."
    if query:
        info = f"Запрос: {query}. " + info

    def fetch(page, selections):
        return get_client().projects(scope=scope, query=query, page=page - 1, size=page_size)

    def browser(dialog, item):
        try:
            open_project(dialog, project_full_name(item))
        except ValueError as error:
            report_ui_error(dialog, "Проект", str(error))

    def browser_action(dialog, item):
        try:
            open_url(project_web_url(project_full_name(item)))
        except ValueError as error:
            report_ui_error(dialog, "Проект", str(error))

    actions = [
        ("Открыть", browser),
        ("Открыть в браузере", browser_action),
    ]
    dialog = PagedListDialog(
        parent,
        scope_title,
        fetch,
        format_project_list_label,
        actions,
        empty="Проекты не найдены.",
        info=info,
    )
    show_modal(dialog)


def open_project(parent, full_name: str, branch: str | None = None, path: str = "") -> None:
    if not require_token(parent):
        return
    ui.message("Открываю проект…")

    def work():
        client = get_client()
        project = client.project(full_name)
        branch_name = branch or str(project.get("defaultBranch") or "main")
        return project, branch_name

    def done(outcome: Outcome):
        if not outcome.ok:
            report_ui_error(parent, "Не удалось открыть проект", str(outcome.error))
            return
        if not getattr(parent, "alive", True):
            return
        project, branch_name = outcome.value
        dialog = ProjectBrowserDialog(parent, project, branch_name, path)
        show_modal(dialog)

    run_async(work, done)


def open_project_reference(parent, text: str) -> None:
    """Open a pasted project, issue or merge-request address."""
    if not require_token(parent):
        return
    try:
        reference = parse_project_ref(text)
    except ValueError as error:
        report_ui_error(parent, "Ссылка GitFlic", str(error))
        return
    if reference["kind"] == "issue":
        from .issues import show_issue

        show_issue(parent, reference["full_name"], reference["number"])
    elif reference["kind"] == "merge_request":
        from .merge_requests import show_merge_request

        show_merge_request(parent, reference["full_name"], reference["number"])
    else:
        open_project(parent, reference["full_name"])


class ProjectBrowserDialog(PagedListDialog):
    def __init__(self, parent, project: dict, branch: str, path: str = ""):
        self.project = project
        self.full_name = project_full_name(project)
        self.branch = branch or "main"
        self.path = str(path or "").strip("/")
        self.project_title = str(project.get("title") or project.get("alias") or self.full_name)
        actions = [
            ("Открыть", self._open_selected),
            ("На уровень выше", self._go_up, False),
            ("Сменить ветку…", self._choose_branch, False),
            ("Задачи", self._show_issues, False),
            ("Запросы на слияние", self._show_requests, False),
            ("Коммиты", self._show_commits, False),
            ("Релизы", self._show_releases, False),
            ("CI/CD", self._show_pipelines, False),
            ("О проекте", self._about, False),
        ]
        super().__init__(
            parent,
            f"GitFlic — {self.full_name}",
            self._fetch_files,
            self._file_label,
            actions,
            empty="В этой папке нет файлов.",
            info=self._info_text(),
            size=(840, 640),
        )

    def _info_text(self) -> str:
        folder = self.path or "корень проекта"
        visibility = "закрытый" if self.project.get("private") else "публичный"
        return (
            f"Проект: {self.project_title} ({self.full_name}), {visibility}.\n"
            f"Ветка: {self.branch}. Текущая папка: {folder}.\n"
            "Enter открывает папку или файл. Клавиша «Приложения» показывает все действия."
        )

    def _fetch_files(self, page, selections):
        return get_client().files(
            self.full_name,
            self.branch,
            self.path,
            page=page - 1,
            size=items_per_page(),
        )

    @staticmethod
    def _is_tree(item: dict) -> bool:
        return bool(item.get("isTree") or item.get("tree"))

    def _file_label(self, item: dict) -> str:
        path = str(item.get("path") or "")
        name = path.rsplit("/", 1)[-1] or str(item.get("filename") or item.get("baseName") or "Без имени")
        return ("Папка: " if self._is_tree(item) else "Файл: ") + name

    def _open_selected(self, dialog, item):
        path = str(item.get("path") or "")
        if self._is_tree(item):
            self.path = path.strip("/")
            self.set_info(self._info_text())
            self.load(1)
            return
        if not path:
            ui.message("У элемента не указан путь.")
            return
        viewer = FileViewerDialog(self, self.full_name, self.branch, path)
        show_modal(viewer)

    def _go_up(self, dialog, item):
        if not self.path:
            ui.message("Вы уже в корне проекта.")
            return
        self.path = self.path.rsplit("/", 1)[0] if "/" in self.path else ""
        self.set_info(self._info_text())
        self.load(1)

    def _choose_branch(self, dialog, item):
        ui.message("Загружаю список веток…")

        def work():
            return get_client().branches_all(self.full_name)

        def done(outcome: Outcome):
            if not self.alive:
                return
            if not outcome.ok:
                report_ui_error(self, "Ветки проекта", str(outcome.error))
                return
            branches = [branch for branch in outcome.value if isinstance(branch, dict) and branch.get("name")]
            names = [str(branch["name"]) for branch in branches]
            if not names:
                ui.message("В проекте не найдено ни одной ветки.")
                self.listbox.SetFocus()
                return
            current = names.index(self.branch) if self.branch in names else 0
            selection = ask_choice(self, "Сменить ветку", f"Ветка проекта {self.full_name}:", names, current)
            if selection is None:
                self.listbox.SetFocus()
                return
            chosen = names[selection]
            if chosen == self.branch:
                self.listbox.SetFocus()
                return
            self.branch = chosen
            self.path = ""
            self.set_info(self._info_text())
            ui.message(f"Выбрана ветка: {chosen}.")
            self.load(1)

        run_async(work, done)

    def _show_issues(self, dialog, item):
        from .issues import IssuesDialog

        show_modal(IssuesDialog(self, self.full_name))

    def _show_requests(self, dialog, item):
        from .merge_requests import MergeRequestsDialog

        show_modal(MergeRequestsDialog(self, self.full_name))

    def _show_commits(self, dialog, item):
        show_modal(CommitsDialog(self, self.full_name, self.branch))

    def _show_releases(self, dialog, item):
        from .releases import ReleasesDialog

        show_modal(ReleasesDialog(self, self.full_name))

    def _show_pipelines(self, dialog, item):
        from .cicd import PipelinesDialog

        show_modal(PipelinesDialog(self, self.full_name))

    def _about(self, dialog, item):
        buttons = [
            ("Открыть в браузере", lambda d: open_url(project_web_url(self.full_name))),
            ("Копировать адрес", lambda d: copy_to_clipboard(project_web_url(self.full_name), "Адрес проекта скопирован.")),
        ]
        info = TextViewDialog(self, f"О проекте {self.full_name}", format_project_text(self.project), buttons)
        show_modal(info)


class CommitsDialog(PagedListDialog):
    def __init__(self, parent, full_name: str, branch: str):
        self.full_name = full_name
        self.branch = branch
        page_size = items_per_page()

        def fetch(page, selections):
            return get_client().commits(full_name, branch, page=page - 1, size=page_size)

        actions = [
            ("Подробнее", self._details),
            ("Копировать хеш", self._copy_hash),
        ]
        super().__init__(
            parent,
            f"Коммиты GitFlic — {full_name}, ветка {branch}",
            fetch,
            format_commit_label,
            actions,
            empty="В этой ветке нет коммитов.",
            info=f"Коммиты ветки {branch} проекта {full_name}. Enter открывает подробности коммита.",
        )

    def _details(self, dialog, item):
        commit_hash = str(item.get("hash") or "")
        buttons = [("Копировать хеш", lambda d: copy_to_clipboard(commit_hash, "Хеш коммита скопирован."))]
        show_modal(TextViewDialog(self, "Сведения о коммите", format_commit_text(item), buttons))

    def _copy_hash(self, dialog, item):
        commit_hash = str(item.get("hash") or "")
        if commit_hash:
            copy_to_clipboard(commit_hash, "Хеш коммита скопирован.")
        else:
            ui.message("У коммита нет хеша.")


class FileViewerDialog(TextViewDialog):
    """Read a text file, search it, go to a line, or save the exact blob."""

    def __init__(self, parent, full_name: str, branch: str, path: str):
        self.full_name = full_name
        self.branch = branch
        self.path = path
        self.commit_hash: str | None = None
        self.loaded_text: str | None = None
        self.encoding = ""
        self.loaded_bytes = 0
        self.truncated = False
        self.binary = False
        self._search_term: str | None = None
        self._search_pos = 0
        self._body_offset = 0
        title = "Файл: " + path.rsplit("/", 1)[-1]
        buttons = [
            ("Сохранить файл…", self._save),
            ("Копировать содержимое", self._copy_content),
            ("Копировать путь", self._copy_path),
        ]
        super().__init__(
            parent,
            title,
            "Загрузка файла…",
            buttons,
            label=f"Содержимое файла {path} в ветке {branch}:",
            wrap=bool(get_pref("wrapFileText")),
        )
        self._save_button = self.button("Сохранить файл…")
        self._copy_button = self.button("Копировать содержимое")
        if self._save_button is not None:
            self._save_button.Disable()
        if self._copy_button is not None:
            self._copy_button.Disable()
        self.load()

    def _on_char_hook(self, event):
        code = event.GetKeyCode()
        if event.ControlDown() and code == ord("F"):
            self._find_prompt()
            return
        if code == wx.WXK_F3:
            self._find_next()
            return
        if event.ControlDown() and code == ord("G"):
            self._goto_line()
            return
        super()._on_char_hook(event)

    def load(self) -> None:
        if not self.alive:
            return
        ui.message("Загружаю файл…")
        self.text.SetValue("Загрузка файла…")

        def work():
            client = get_client()
            commit_hash = client.branch_head(self.full_name, self.branch)
            if is_probably_binary_path(self.path):
                return commit_hash, None, True
            try:
                blob = client.fetch_blob(self.full_name, commit_hash, self.path, max_bytes=MAX_TEXT_BYTES)
            except ApiError as error:
                if error.status == 406:
                    return commit_hash, None, True
                raise
            return commit_hash, blob, False

        def done(outcome: Outcome):
            if not self.alive:
                return
            if not outcome.ok:
                message = "Не удалось открыть файл. " + str(outcome.error)
                self.set_text(message)
                ui.message(message)
                return
            commit_hash, blob, known_binary = outcome.value
            self.commit_hash = commit_hash
            if self._save_button is not None:
                self._save_button.Enable()
            if known_binary:
                self.binary = True
                self.loaded_text = None
                display = (
                    "Двоичный файл. Текстовое содержимое не показывается, чтобы не зачитывать "
                    "бессмысленные символы. Нажмите «Сохранить файл…», чтобы скачать его."
                )
                self.set_text(display)
                ui.message("Файл открыт. Это двоичный файл, его содержимое не зачитывается.")
                return
            decoded = decode_file_bytes(blob.data)
            if decoded.binary:
                self.binary = True
                self.loaded_text = None
                display = (
                    "Файл содержит двоичные данные. Текстовое содержимое не показывается. "
                    "Нажмите «Сохранить файл…», чтобы скачать его."
                )
                self.set_text(display)
                ui.message("Файл открыт. Содержимое выглядит двоичным, поэтому не зачитывается.")
                return
            self.loaded_text = decoded.text
            self.encoding = decoded.encoding
            self.loaded_bytes = len(blob.data)
            self.truncated = blob.truncated
            # Keep the editable positions aligned with the file text itself.
            # wx stores newlines as CRLF internally; putting a header inside
            # the same TextCtrl would shift search selections by the number of
            # header line breaks.  Path and branch are already in the static
            # label and the window title.
            display = decoded.text
            if blob.truncated:
                display += (
                    "\n\n[Показана только начальная часть файла. "
                    "Нажмите «Сохранить файл…», чтобы получить полный файл.]"
                )
            self._body_offset = 0
            self.set_text(display)
            if self._copy_button is not None:
                self._copy_button.Enable()
            if blob.truncated:
                ui.message(
                    "Файл слишком большой. Показана только начальная часть размером "
                    f"{format_size(len(blob.data))}. Полный файл можно сохранить."
                )
            else:
                ui.message(f"Файл открыт. Строк: {len(decoded.text.splitlines())}. Кодировка: {decoded.encoding}.")

        self.run(work, done)

    def _copy_path(self, dialog):
        copy_to_clipboard(self.path, "Путь файла скопирован.")

    def _copy_content(self, dialog):
        if self.loaded_text is None:
            ui.message("Текстовое содержимое файла недоступно.")
            return
        message = "Скопирован показанный фрагмент файла." if self.truncated else "Содержимое файла скопировано."
        copy_to_clipboard(self.loaded_text, message)

    def _save(self, dialog):
        if self.commit_hash is None:
            ui.message("Файл ещё не загружен. Дождитесь окончания загрузки.")
            return
        name = safe_filename(self.path.rsplit("/", 1)[-1] or "file")
        name = unique_path(downloads_dir(), name)
        name = os.path.basename(name)
        chooser = wx.FileDialog(
            self,
            "Сохранить файл GitFlic",
            defaultDir=downloads_dir(),
            defaultFile=name,
            wildcard="Все файлы (*.*)|*.*",
            style=wx.FD_SAVE | wx.FD_OVERWRITE_PROMPT,
        )
        try:
            if chooser.ShowModal() != wx.ID_OK:
                return
            destination = chooser.GetPath()
        finally:
            chooser.Destroy()
        if not destination:
            return
        if self._save_button is not None:
            self._save_button.Disable()
        ui.message("Скачиваю файл…")

        def work():
            return get_client().download_blob(self.full_name, self.commit_hash, self.path, destination)

        def done(outcome: Outcome):
            if not self.alive:
                return
            if self._save_button is not None:
                self._save_button.Enable()
            if not outcome.ok:
                report_ui_error(self, "Не удалось сохранить файл", "Не удалось сохранить файл. " + str(outcome.error))
                return
            ui.message(f"Файл сохранён: {destination}. Размер: {format_size(outcome.value)}.")

        run_async(work, done)

    def _require_text(self) -> bool:
        if self.loaded_text is None:
            ui.message("Текстовое содержимое файла ещё не загружено или недоступно.")
            return False
        return True

    def _find_prompt(self, event=None):
        if not self._require_text():
            return
        term = prompt_text(self, "Поиск в файле", "Что найти в файле:", self._search_term or "")
        if term is None:
            self.text.SetFocus()
            return
        term = term.strip()
        if not term:
            self.text.SetFocus()
            return
        self._search_term = term
        self._search_pos = 0
        self.text.SetFocus()
        self._find_next()

    def _find_next(self, event=None):
        if not self._require_text():
            return
        if not self._search_term:
            self._find_prompt()
            return
        haystack = self.loaded_text or ""
        term = self._search_term
        position = haystack.lower().find(term.lower(), self._search_pos)
        wrapped = False
        if position < 0 and self._search_pos > 0:
            position = haystack.lower().find(term.lower(), 0)
            wrapped = position >= 0
        if position < 0:
            ui.message(f"Текст «{term}» не найден.")
            self.text.SetFocus()
            return
        self._search_pos = position + len(term)
        self.text.SetSelection(self._body_offset + position, self._body_offset + position + len(term))
        self.text.ShowPosition(self._body_offset + position)
        self.text.SetFocus()
        line = haystack.count("\n", 0, position) + 1
        message = f"Найдено, строка {line}."
        if wrapped:
            message += " Поиск продолжен с начала файла."
        ui.message(message)

    def _goto_line(self, event=None):
        if not self._require_text():
            return
        answer = prompt_text(self, "Переход к строке", "Номер строки:", "")
        if answer is None:
            self.text.SetFocus()
            return
        try:
            line_number = int(answer.strip())
        except ValueError:
            ui.message("Введите номер строки числом.")
            self.text.SetFocus()
            return
        lines = (self.loaded_text or "").split("\n")
        if line_number < 1 or line_number > len(lines):
            ui.message(f"В файле строк: {len(lines)}. Введите число от 1 до {len(lines)}.")
            self.text.SetFocus()
            return
        position = sum(len(line) + 1 for line in lines[: line_number - 1])
        self.text.SetSelection(self._body_offset + position, self._body_offset + position)
        self.text.ShowPosition(self._body_offset + position)
        self.text.SetFocus()
        ui.message(f"Строка {line_number}.")
