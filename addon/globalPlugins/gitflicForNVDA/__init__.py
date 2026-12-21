# GitFlic for NVDA
# Copyright (C) 2026 GitFlic for NVDA contributors
# Dialog and command wiring follow githubForNVDA by Mahadeesh and contributors (GPL v2).
# This file is covered by the GNU General Public License, version 2.

"""GitFlic for NVDA: an accessible Russian-first GitFlic client."""

from __future__ import annotations

import os
import time
from pathlib import Path
import webbrowser

import addonHandler
import core as nvdaCore
import globalPluginHandler
import gui
import scriptHandler
import ui
import wx
from gui.settingsDialogs import NVDASettingsDialog
from logHandler import log


addonHandler.initTranslation()

from .core import (  # noqa: E402
    AccessibleDialog,
    Outcome,
    get_client,
    get_clipboard_text,
    has_token,
    load_token,
    open_window_count,
    prompt_text,
    register_prefs,
    run_async,
    say,
    shutdown,
)


def _user_guide_path() -> str:
    try:
        path = addonHandler.getCodeAddon().path
    except Exception:
        return ""
    for language in ("ru", "en"):
        candidate = os.path.join(path, "doc", language, "readme.html")
        if os.path.isfile(candidate):
            return candidate
    return ""


class MainMenuDialog(AccessibleDialog):
    def __init__(self, parent):
        super().__init__(parent, "GitFlic для NVDA", (560, 560), resizable=False)
        sizer = wx.BoxSizer(wx.VERTICAL)
        if has_token():
            intro = "API-токен сохранён. Выберите раздел стрелками и нажмите Enter."
        else:
            intro = (
                "API-токен пока не сохранён. Откройте меню NVDA, «Параметры», «Настройки», "
                "раздел «GitFlic для NVDA» и вставьте API-токен."
            )
        status_label = wx.StaticText(self, label=intro)
        status_label.Wrap(510)
        sizer.Add(status_label, 0, wx.ALL, 8)
        sizer.Add(wx.StaticText(self, label="Разделы:"), 0, wx.LEFT | wx.RIGHT | wx.TOP, 8)

        from .projects import open_project_reference, search_public_projects, show_my_projects

        entries = [
            ("Мои проекты", lambda: show_my_projects(self)),
            ("Поиск публичных проектов", lambda: search_public_projects(self)),
            ("Открыть проект, задачу или ссылку", self.open_by_name),
            ("Проверить подключение к GitFlic", self.check_connection),
        ]
        docs = _user_guide_path()
        if docs:
            entries.append(("Руководство пользователя", lambda: self.open_guide(docs)))
        entries.append(("О дополнении", self.about))
        self.entries = entries
        self.listbox = wx.ListBox(self, choices=[label for label, _action in entries], size=(500, 300))
        self.listbox.SetSelection(0)
        self.listbox.enter_action = self.choose
        self.listbox.Bind(wx.EVT_LISTBOX_DCLICK, lambda event: self.choose())
        sizer.Add(self.listbox, 1, wx.EXPAND | wx.ALL, 8)
        sizer.Add(self.close_button("Выход"), 0, wx.ALIGN_RIGHT | wx.ALL, 8)
        self.layout(sizer, fit=True, focus=self.listbox)

    def choose(self):
        index = self.listbox.GetSelection()
        if index != wx.NOT_FOUND:
            self.entries[index][1]()

    def open_by_name(self):
        clip = get_clipboard_text().strip()
        start = ""
        if clip and len(clip) < 300 and "\n" not in clip:
            try:
                from .api import parse_project_ref

                parse_project_ref(clip)
                start = clip
            except ValueError:
                pass
        text = prompt_text(
            self,
            "Открыть проект GitFlic",
            "Вставьте ссылку GitFlic или имя проекта владелец/название:",
            start,
        )
        if text is None:
            self.listbox.SetFocus()
            return
        text = text.strip()
        if not text:
            ui.message("Ссылка или имя проекта не указаны.")
            self.listbox.SetFocus()
            return
        from .projects import open_project_reference

        open_project_reference(self, text)

    def check_connection(self):
        if not has_token():
            say("API-токен GitFlic не сохранён. Откройте настройки GitFlic для NVDA.")
            return
        say("Проверяю подключение к GitFlic…")

        def work():
            return get_client().me()

        def done(outcome: Outcome):
            if outcome.ok and isinstance(outcome.value, dict):
                user = outcome.value
                name = str(user.get("fullName") or user.get("username") or "пользователь GitFlic").strip()
                say(f"Подключение к GitFlic работает. Пользователь: {name}.")
            else:
                say(f"Не удалось подключиться к GitFlic. {outcome.error or ''}")

        run_async(work, done)

    def open_guide(self, path: str):
        try:
            webbrowser.open(Path(path).resolve().as_uri())
        except Exception:
            ui.message("Не удалось открыть руководство.")

    def about(self):
        from .core import TextViewDialog, show_modal

        text = (
            "GitFlic для NVDA, версия 0.3.0.\n\n"
            "Доступная работа с GitFlic через обычные окна NVDA: проекты, файлы, коммиты, "
            "задачи, запросы на слияние, релизы и CI/CD.\n\n"
            "Дополнение использует официальный REST API GitFlic. API-токен хранится зашифрованным "
            "средствами Windows и отправляется только на api.gitflic.ru. Дополнение не имеет "
            "сочетаний клавиш по умолчанию: назначьте их в меню NVDA, «Параметры», «Жесты ввода», "
            "категория «GitFlic для NVDA».\n\n"
            "Часть общих приёмов интерфейса и хранения токена заимствована из githubForNVDA "
            "автора Mahadeesh и участников проекта. Лицензия GNU GPL v2."
        )
        show_modal(TextViewDialog(self, "О GitFlic для NVDA", text))


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
    # Translators: input-gestures category of the add-on.
    scriptCategory = "GitFlic для NVDA"

    def __init__(self):
        super().__init__()
        self._open = False
        self._quiet_until = 0.0
        self._toolsItem = None
        self._toolsTimer = None
        register_prefs()
        from .settings import GitFlicSettingsPanel

        self._panel = GitFlicSettingsPanel
        if self._panel not in NVDASettingsDialog.categoryClasses:
            NVDASettingsDialog.categoryClasses.append(self._panel)
        self._addToolsMenuItem()
        self._scheduleToolsItemLast(500)
        try:
            nvdaCore.postNvdaStartup.register(self._onPostNvdaStartup)
        except Exception:
            log.debugWarning("GitFlic for NVDA: could not register post-startup action", exc_info=True)

    def _addToolsMenuItem(self):
        try:
            tray = gui.mainFrame.sysTrayIcon
            self._toolsItem = tray.toolsMenu.Append(wx.ID_ANY, "GitFlic для NVDA")
            tray.Bind(wx.EVT_MENU, self._onToolsMenuItem, self._toolsItem)
        except Exception:
            self._toolsItem = None
            log.debugWarning("GitFlic for NVDA: could not add the Tools menu item", exc_info=True)

    def _removeToolsMenuItem(self):
        if self._toolsItem is None:
            return
        try:
            tray = gui.mainFrame.sysTrayIcon
            tray.Unbind(wx.EVT_MENU, source=self._toolsItem)
            tray.toolsMenu.Remove(self._toolsItem)
        except Exception:
            log.debugWarning("GitFlic for NVDA: could not remove the Tools menu item", exc_info=True)
        self._toolsItem = None

    def _onToolsMenuItem(self, event):
        wx.CallAfter(self._guard, self._open_main_menu)

    def _onPostNvdaStartup(self):
        # Other add-ons may add their own items during startup. Move our item
        # to the bottom only after all of them have finished doing so.
        wx.CallAfter(self._ensureToolsItemLast)
        self._scheduleToolsItemLast(2000)

    def _scheduleToolsItemLast(self, delay_ms: int) -> None:
        try:
            if self._toolsTimer is not None:
                self._toolsTimer.Stop()
            self._toolsTimer = wx.CallLater(delay_ms, self._ensureToolsItemLast)
        except Exception:
            log.debugWarning("GitFlic for NVDA: could not schedule the Tools menu order", exc_info=True)

    def _ensureToolsItemLast(self) -> None:
        item = self._toolsItem
        if item is None:
            return
        try:
            tray = gui.mainFrame.sysTrayIcon
            menu = tray.toolsMenu
            items = menu.GetMenuItems()
            if not items:
                return
            item_id = item.GetId() if hasattr(item, "GetId") else item
            last_id = items[-1].GetId() if hasattr(items[-1], "GetId") else -1
            if last_id == item_id:
                return
            menu.Remove(item)
            menu.Append(item)
        except Exception:
            log.debugWarning("GitFlic for NVDA: could not move the Tools menu item to the end", exc_info=True)

    def terminate(self):
        try:
            try:
                nvdaCore.postNvdaStartup.unregister(self._onPostNvdaStartup)
            except Exception:
                pass
            if self._toolsTimer is not None:
                try:
                    self._toolsTimer.Stop()
                except Exception:
                    pass
                self._toolsTimer = None
            self._removeToolsMenuItem()
            if self._panel in NVDASettingsDialog.categoryClasses:
                NVDASettingsDialog.categoryClasses.remove(self._panel)
            shutdown()
        except Exception:
            log.error("GitFlic for NVDA: error while shutting down", exc_info=True)
        super().terminate()

    def _guard(self, function):
        if self._open or open_window_count() or time.monotonic() < self._quiet_until:
            ui.message("Окно GitFlic для NVDA уже открыто.")
            return
        self._open = True
        started = time.monotonic()
        try:
            function()
            if time.monotonic() - started < 1.0:
                self._quiet_until = time.monotonic() + 2.0
        except Exception:
            log.error("GitFlic for NVDA: window failed", exc_info=True)
            ui.message("Произошла ошибка при открытии окна. Подробности записаны в журнал NVDA.")
        finally:
            self._open = False

    def _open_main_menu(self):
        from .core import show_modal

        show_modal(MainMenuDialog(gui.mainFrame))

    @scriptHandler.script(
        description="Открывает главное меню GitFlic для NVDA",
    )
    def script_openMainMenu(self, gesture):
        wx.CallAfter(self._guard, self._open_main_menu)

    @scriptHandler.script(
        description="Проверяет подключение к GitFlic и сообщает имя пользователя",
    )
    def script_checkConnection(self, gesture):
        if not has_token():
            ui.message("API-токен GitFlic не сохранён. Откройте настройки GitFlic для NVDA.")
            return
        ui.message("Проверяю подключение к GitFlic…")

        def work():
            return get_client().me()

        def done(outcome: Outcome):
            if outcome.ok and isinstance(outcome.value, dict):
                user = outcome.value
                name = str(user.get("fullName") or user.get("username") or "пользователь GitFlic").strip()
                ui.message(f"Подключение к GitFlic работает. Пользователь: {name}.")
            else:
                ui.message(f"Не удалось подключиться к GitFlic. {outcome.error or ''}")

        run_async(work, done)
