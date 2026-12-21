# GitFlic for NVDA — read-only CI/CD pipelines and jobs.

"""Accessible pipeline list, job list and job details.

GitFlic's public REST API exposes pipeline and job metadata but no method for
reading the text of a job log.  The task page in the browser is where logs can
be viewed; the add-on opens it on request.
"""

from __future__ import annotations

import ui

from .api import job_web_url, pipeline_web_url
from .core import (
    PagedListDialog,
    TextViewDialog,
    copy_to_clipboard,
    get_client,
    items_per_page,
    open_url,
    show_modal,
)
from .formatting import (
    format_job_label,
    format_job_text,
    format_pipeline_label,
    format_pipeline_text,
)


class PipelinesDialog(PagedListDialog):
    def __init__(self, parent, full_name: str):
        self.full_name = full_name
        page_size = items_per_page()

        def fetch(page, selections):
            return get_client().pipelines(full_name, page=page - 1, size=page_size)

        actions = [
            ("Открыть", self._show_jobs),
            ("Сведения о конвейере", self._details),
            ("Открыть в браузере", self._open_in_browser),
            ("Копировать ссылку", self._copy_link),
        ]
        super().__init__(
            parent,
            f"CI/CD GitFlic — {full_name}",
            fetch,
            format_pipeline_label,
            actions,
            empty="В проекте нет конвейеров CI/CD.",
            info=(
                f"Конвейеры проекта {full_name}. Enter открывает задачи выбранного конвейера. "
                "Текст журналов API GitFlic не отдаёт: открою страницу в браузере по пункту "
                "«Открыть в браузере»."
            ),
        )

    def _details(self, dialog, item):
        local_id = item.get("localId", "?")
        buttons = [
            ("Открыть в браузере", lambda d: open_url(pipeline_web_url(self.full_name, local_id))),
            (
                "Копировать ссылку",
                lambda d: copy_to_clipboard(
                    pipeline_web_url(self.full_name, local_id),
                    "Ссылка на конвейер скопирована.",
                ),
            ),
        ]
        show_modal(
            TextViewDialog(
                self,
                f"Конвейер №{local_id}",
                format_pipeline_text(item),
                buttons,
                label=f"Сведения о конвейере №{local_id} проекта {self.full_name}:",
            )
        )

    def _show_jobs(self, dialog, item):
        local_id = item.get("localId")
        if local_id is None:
            ui.message("У конвейера не указан номер.")
            return
        show_modal(JobsDialog(self, self.full_name, local_id, pipeline=item))

    def _open_in_browser(self, dialog, item):
        local_id = item.get("localId")
        if local_id is None:
            ui.message("У конвейера не указан номер.")
            return
        open_url(pipeline_web_url(self.full_name, local_id))

    def _copy_link(self, dialog, item):
        local_id = item.get("localId")
        if local_id is None:
            ui.message("У конвейера не указан номер.")
            return
        copy_to_clipboard(pipeline_web_url(self.full_name, local_id), "Ссылка на конвейер скопирована.")


class JobsDialog(PagedListDialog):
    def __init__(self, parent, full_name: str, pipeline_local_id, pipeline: dict | None = None):
        self.full_name = full_name
        self.pipeline_local_id = pipeline_local_id
        self.pipeline = pipeline
        page_size = items_per_page()

        def fetch(page, selections):
            return get_client().pipeline_jobs(
                full_name,
                pipeline_local_id,
                page=page - 1,
                size=page_size,
            )

        actions = [
            ("Подробнее", self._details),
            ("Открыть в браузере", self._open_in_browser),
            ("Копировать ссылку", self._copy_link),
        ]
        info_lines = []
        if isinstance(pipeline, dict):
            info_lines.append(format_pipeline_label(pipeline))
        info_lines.append(
            f"Задачи конвейера №{pipeline_local_id} проекта {full_name}. "
            "Enter открывает подробности задачи. Текст журнала API GitFlic не отдаёт — "
            "откройте задачу в браузере кнопкой «Открыть в браузере»."
        )
        super().__init__(
            parent,
            f"Задачи конвейера №{pipeline_local_id} — {full_name}",
            fetch,
            format_job_label,
            actions,
            empty="У этого конвейера нет задач.",
            info="\n".join(info_lines),
        )

    def _details(self, dialog, item):
        local_id = item.get("localId", "?")
        name = str(item.get("name") or "Без названия").strip()
        buttons = [
            ("Открыть в браузере", lambda d: open_url(job_web_url(self.full_name, local_id))),
            (
                "Копировать ссылку",
                lambda d: copy_to_clipboard(
                    job_web_url(self.full_name, local_id),
                    "Ссылка на задачу скопирована.",
                ),
            ),
        ]
        show_modal(
            TextViewDialog(
                self,
                f"Задача №{local_id}: {name}",
                format_job_text(item),
                buttons,
                label=f"Сведения о задаче №{local_id} проекта {self.full_name}:",
            )
        )

    def _open_in_browser(self, dialog, item):
        local_id = item.get("localId")
        if local_id is None:
            ui.message("У задачи не указан номер.")
            return
        open_url(job_web_url(self.full_name, local_id))

    def _copy_link(self, dialog, item):
        local_id = item.get("localId")
        if local_id is None:
            ui.message("У задачи не указан номер.")
            return
        copy_to_clipboard(job_web_url(self.full_name, local_id), "Ссылка на задачу скопирована.")
