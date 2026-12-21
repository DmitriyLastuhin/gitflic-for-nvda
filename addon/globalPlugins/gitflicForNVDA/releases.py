# GitFlic for NVDA — releases.

"""Accessible read-only release list and release description windows."""

from __future__ import annotations

import ui

from .api import release_web_url
from .core import (
    PagedListDialog,
    TextViewDialog,
    copy_to_clipboard,
    get_client,
    items_per_page,
    open_url,
    show_modal,
)
from .formatting import format_release_label, format_release_text


class ReleasesDialog(PagedListDialog):
    def __init__(self, parent, full_name: str):
        self.full_name = full_name
        page_size = items_per_page()

        def fetch(page, selections):
            return get_client().releases(full_name, page=page - 1, size=page_size)

        actions = [
            ("Открыть", self._open),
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
                f"Релизы проекта {full_name}. Enter открывает описание и список вложений. "
                "Фильтр по этой странице — Ctrl+F."
            ),
        )

    def _open(self, dialog, item):
        show_modal(ReleaseDialog(self, self.full_name, item))

    def _open_in_browser(self, dialog, item):
        release_id = str(item.get("id") or "")
        if not release_id:
            ui.message("У релиза не указан идентификатор.")
            return
        open_url(release_web_url(self.full_name, release_id))

    def _copy_link(self, dialog, item):
        release_id = str(item.get("id") or "")
        if not release_id:
            ui.message("У релиза не указан идентификатор.")
            return
        copy_to_clipboard(release_web_url(self.full_name, release_id), "Ссылка на релиз скопирована.")


class ReleaseDialog(TextViewDialog):
    def __init__(self, parent, full_name: str, release: dict):
        self.full_name = full_name
        self.release = release if isinstance(release, dict) else {}
        buttons = [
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

    def _open_in_browser(self, dialog=None):
        release_id = str(self.release.get("id") or "")
        if not release_id:
            ui.message("У релиза не указан идентификатор.")
            return
        open_url(release_web_url(self.full_name, release_id))

    def _copy_link(self, dialog=None):
        release_id = str(self.release.get("id") or "")
        if not release_id:
            ui.message("У релиза не указан идентификатор.")
            return
        copy_to_clipboard(release_web_url(self.full_name, release_id), "Ссылка на релиз скопирована.")
