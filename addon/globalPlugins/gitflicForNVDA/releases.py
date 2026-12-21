# GitFlic for NVDA — releases.

"""Accessible release list, release editor and attachment upload windows."""

from __future__ import annotations

import os

import ui
import wx

from .api import release_web_url
from .core import (
    PagedListDialog,
    TextViewDialog,
    ask_form,
    copy_to_clipboard,
    downloads_dir,
    get_client,
    items_per_page,
    open_url,
    show_modal,
)
from .formatting import format_release_label, format_release_text
from .issues import submit_mutation


class ReleasesDialog(PagedListDialog):
    def __init__(self, parent, full_name: str):
        self.full_name = full_name
        self._busy = False
        page_size = items_per_page()

        def fetch(page, selections):
            return get_client().releases(full_name, page=page - 1, size=page_size)

        actions = [
            ("Открыть", self._open),
            ("Новый релиз", self._new_release, False),
            ("Открыть в браузере", self._open_in_browser),
            ("Копировать ссылку", self._copy_link),
        ]
        super().__init__(
            parent,
            f"Релизы GitFlic — {full_name}",
            fetch,
            format_release_label,
            actions,
            empty="В проекте пока нет релизов.",
            info=(
                f"Релизы проекта {full_name}. Enter открывает описание и вложения. "
                "«Новый релиз» создаёт релиз для существующего тега. Фильтр по этой странице — Ctrl+F."
            ),
        )

    def _open(self, dialog, item):
        detail = ReleaseDialog(self, self.full_name, item)
        show_modal(detail)
        if detail.changed and self.alive:
            self.reload()

    def _new_release(self, dialog, item):
        values = ask_form(
            self,
            f"Новый релиз — {self.full_name}",
            [
                ("Название релиза:", "title", False, "", True),
                ("Тег релиза:", "tagName", False, "", True),
                ("Описание релиза:", "description", True, "", False),
            ],
            choices=[("Тип релиза:", "pre", ["Стабильный релиз", "Предварительный релиз"], 0)],
            ok_label="Создать релиз",
            intro=(
                f"Новый релиз в проекте {self.full_name}. Тег должен уже существовать "
                "в проекте. Описание можно оставить пустым."
            ),
        )
        if values is None:
            self.listbox.SetFocus()
            return
        title = values["title"].strip()
        tag_name = values["tagName"].strip()
        description = values["description"]
        pre_release = bool(values["pre"])

        def work():
            return get_client().create_release(
                self.full_name,
                title,
                tag_name,
                description,
                pre_release=pre_release,
            )

        def success(result):
            ui.message(f"Релиз «{title}» создан.")
            self.load(1)

        submit_mutation(self, work, success, "Не удалось создать релиз", "Создаю релиз…")

    def _release_id(self, item) -> str:
        return str(item.get("id") or "").strip()

    def _open_in_browser(self, dialog, item):
        release_id = self._release_id(item)
        if not release_id:
            ui.message("У релиза не указан идентификатор.")
            return
        open_url(release_web_url(self.full_name, release_id))

    def _copy_link(self, dialog, item):
        release_id = self._release_id(item)
        if not release_id:
            ui.message("У релиза не указан идентификатор.")
            return
        copy_to_clipboard(release_web_url(self.full_name, release_id), "Ссылка на релиз скопирована.")


class ReleaseDialog(TextViewDialog):
    def __init__(self, parent, full_name: str, release: dict):
        self.full_name = full_name
        self.release = release if isinstance(release, dict) else {}
        self.changed = False
        self._busy = False
        buttons = [
            ("Изменить релиз", self._edit_release),
            ("Загрузить вложение…", self._upload_attachment),
            ("Открыть в браузере", self._open_in_browser),
            ("Копировать ссылку", self._copy_link),
        ]
        title = str(self.release.get("title") or "Релиз")
        tag = str(self.release.get("tagName") or "").strip()
        label = f"Релиз {tag or title} проекта {full_name}:"
        super().__init__(
            parent,
            f"Релиз: {title}",
            format_release_text(self.release),
            buttons,
            label=label,
        )

    def _refresh_text(self):
        self.set_text(format_release_text(self.release))
        title = str(self.release.get("title") or "Релиз").strip()
        self.SetTitle(f"Релиз: {title}")

    def _release_id(self) -> str:
        return str(self.release.get("id") or "").strip()

    def _open_in_browser(self, dialog=None):
        release_id = self._release_id()
        if not release_id:
            ui.message("У релиза не указан идентификатор.")
            return
        open_url(release_web_url(self.full_name, release_id))

    def _copy_link(self, dialog=None):
        release_id = self._release_id()
        if not release_id:
            ui.message("У релиза не указан идентификатор.")
            return
        copy_to_clipboard(release_web_url(self.full_name, release_id), "Ссылка на релиз скопирована.")

    def _edit_release(self, dialog=None):
        release_id = self._release_id()
        if not release_id:
            ui.message("У релиза не указан идентификатор.")
            return
        current_title = str(self.release.get("title") or "")
        current_tag = str(self.release.get("tagName") or "")
        current_description = str(self.release.get("description") or "")
        pre_release = self.release.get("preRelease") is True
        values = ask_form(
            self,
            f"Изменить релиз — {current_title or current_tag}",
            [
                ("Название релиза:", "title", False, current_title, True),
                ("Тег релиза:", "tagName", False, current_tag, True),
                ("Описание релиза:", "description", True, current_description, False),
            ],
            choices=[
                (
                    "Тип релиза:",
                    "pre",
                    ["Стабильный релиз", "Предварительный релиз"],
                    1 if pre_release else 0,
                )
            ],
            ok_label="Сохранить изменения",
            intro="Будут изменены только выбранные поля релиза. Вложения сохранятся.",
        )
        if values is None:
            self.text.SetFocus()
            return
        title = values["title"].strip()
        tag_name = values["tagName"].strip()
        description = values["description"]
        new_pre_release = bool(values["pre"])
        if (
            title == current_title
            and tag_name == current_tag
            and description == current_description
            and new_pre_release == pre_release
        ):
            ui.message("Данные релиза не изменились.")
            self.text.SetFocus()
            return

        def work():
            return get_client().edit_release(
                self.full_name,
                release_id,
                title=title,
                description=description,
                tag_name=tag_name,
                pre_release=new_pre_release,
            )

        def success(result):
            self.release = result
            self.changed = True
            self._refresh_text()
            ui.message("Релиз сохранён.")

        submit_mutation(self, work, success, "Не удалось изменить релиз", "Сохраняю релиз…")

    def _upload_attachment(self, dialog=None):
        if self._busy:
            ui.message("Предыдущее действие ещё выполняется. Подождите.")
            return
        release_id = self._release_id()
        if not release_id:
            ui.message("У релиза не указан идентификатор.")
            return
        chooser = wx.FileDialog(
            self,
            "Выбрать файл для вложения релиза GitFlic",
            defaultDir=downloads_dir(),
            wildcard="Все файлы (*.*)|*.*",
            style=wx.FD_OPEN | wx.FD_FILE_MUST_EXIST,
        )
        try:
            if chooser.ShowModal() != wx.ID_OK:
                return
            path = chooser.GetPath()
        finally:
            chooser.Destroy()
        if not path:
            return
        name = os.path.basename(path)

        def work():
            return get_client().add_release_file(self.full_name, release_id, path)

        def success(result):
            self.release = result
            self.changed = True
            self._refresh_text()
            ui.message(f"Вложение «{name}» загружено.")

        submit_mutation(self, work, success, "Не удалось загрузить вложение", "Загружаю вложение…")
