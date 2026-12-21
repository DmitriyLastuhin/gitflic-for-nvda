"""Архивный development-only in-process smoke test for GitFlic for NVDA.

This file is copied beside the add-on inside the throw-away portable NVDA
profile. It is not part of the add-on package. It drives the real windows
through wx timers and records what they contain. No token is written to the
result file. Пути, имя проверяемого проекта и тестовые данные конкретной среды
задаются переменными окружения; это исторический стенд, а не набор для CI.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import time
import traceback

import globalPluginHandler
import gui
import ui
import wx
from logHandler import log


ROOT = Path(os.environ.get("GITFLIC_SELFTEST_ROOT", Path(__file__).resolve().parents[2]))
RESULT = Path(os.environ.get("GITFLIC_SELFTEST_RESULT", ROOT / ".research" / "nvda-selftest.json"))
FIXTURES = Path(os.environ.get("GITFLIC_SELFTEST_FIXTURES", ROOT / ".research"))
TOKEN_FILE = os.environ.get("GITFLIC_TOKEN_FILE", "")
SAMPLE_PROJECT = os.environ.get("GITFLIC_SELFTEST_PROJECT", "")
SAMPLE_BRANCH = os.environ.get("GITFLIC_SELFTEST_BRANCH", "main")
SAMPLE_TEXT_PATH = os.environ.get("GITFLIC_SELFTEST_TEXT_PATH", "README.md")
SAMPLE_BINARY_PATH = os.environ.get("GITFLIC_SELFTEST_BINARY_PATH", "")
SAMPLE_TEXT_CONTAINS = os.environ.get("GITFLIC_SELFTEST_TEXT_CONTAINS", "")
SAMPLE_SEARCH_TERM = os.environ.get("GITFLIC_SELFTEST_SEARCH_TERM", "README")


def required(name, value):
    if not value:
        raise RuntimeError(f"Не задана переменная окружения {name}")
    return value


def check(condition, message="check failed"):
    # NVDA runs Python with -O, where bare assert statements are removed.
    if not condition:
        raise AssertionError(message)


class GlobalPlugin(globalPluginHandler.GlobalPlugin):
    def __init__(self):
        super().__init__()
        self._result = {"startedAt": time.strftime("%Y-%m-%d %H:%M:%S"), "steps": {}, "done": False}
        self._steps = [
            ("import", self.step_import),
            ("token_store", self.step_token_store),
            ("main_menu", self.step_main_menu),
            ("project_dialog", self.step_project_dialog),
            ("file_text", self.step_file_text),
            ("file_binary", self.step_file_binary),
            ("issues_list", self.step_issues_list),
            ("issue_dialog", self.step_issue_dialog),
            ("merge_requests_list", self.step_merge_requests_list),
            ("merge_request_dialog", self.step_merge_request_dialog),
            ("cleanup_token", self.step_cleanup_token),
        ]
        self._index = 0
        self._timer = wx.CallLater(4000, self._advance)
        self._watchdog = wx.CallLater(95000, self._force_finish)

    def terminate(self):
        try:
            self._timer.Stop()
        except Exception:
            pass
        super().terminate()

    def _save(self):
        RESULT.parent.mkdir(exist_ok=True)
        temporary = RESULT.with_suffix(".tmp")
        temporary.write_text(json.dumps(self._result, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temporary, RESULT)

    def _force_finish(self):
        self._result["watchdog"] = True
        self._result["done"] = True
        self._save()
        os._exit(0)

    def _advance(self):
        if self._index >= len(self._steps):
            self._result["done"] = True
            self._result["finishedAt"] = time.strftime("%Y-%m-%d %H:%M:%S")
            self._save()
            wx.CallLater(500, os._exit, 0)
            return
        name, function = self._steps[self._index]
        self._index += 1
        try:
            details = function()
            self._result["steps"][name] = {"ok": True, "details": details}
        except _AsyncStarted:
            return
        except Exception:
            self._result["steps"][name] = {"ok": False, "error": traceback.format_exc()}
        self._save()
        wx.CallLater(150, self._advance)

    def _advance_soon(self):
        wx.CallLater(200, self._advance)

    def _dialog(self, name, dialog, ready, inspect, timeout=30.0):
        started = time.monotonic()
        state = {"done": False}

        def poll():
            if state["done"]:
                return
            if not dialog.alive:
                self._result["steps"][name] = {"ok": False, "error": "dialog closed unexpectedly"}
                self._save()
                state["done"] = True
                return
            if ready(dialog):
                state["done"] = True
                try:
                    self._result["steps"][name] = {"ok": True, "details": inspect(dialog)}
                except Exception:
                    self._result["steps"][name] = {"ok": False, "error": traceback.format_exc()}
                self._save()
                dialog.request_close()
                return
            if time.monotonic() - started > timeout:
                state["done"] = True
                self._result["steps"][name] = {"ok": False, "error": "timeout waiting for dialog", "details": {"loading": getattr(dialog, "_loading", None), "text": getattr(getattr(dialog, "text", None), "GetValue", lambda: "")()[:300]}}
                self._save()
                dialog.request_close()
                return
            wx.CallLater(100, poll)

        wx.CallLater(200, poll)
        from globalPlugins.gitflicForNVDA.core import show_modal

        show_modal(dialog)
        self._advance_soon()
        raise _AsyncStarted()

    def step_import(self):
        import globalPlugins.gitflicForNVDA as addon
        from gui.settingsDialogs import NVDASettingsDialog

        titles = [getattr(panel, "title", "") for panel in NVDASettingsDialog.categoryClasses]
        check("GitFlic для NVDA" in titles, "settings category is not registered")
        return {"name": addon.__name__, "settingsRegistered": True}

    def step_token_store(self):
        from globalPlugins.gitflicForNVDA import core

        token = Path(required("GITFLIC_TOKEN_FILE", TOKEN_FILE)).read_text(encoding="utf-8-sig").strip()
        check(core.load_token() == token, "preloaded DPAPI token did not load")
        raw = Path(core._token_store().path).read_bytes()
        check(token.encode("utf-8") not in raw, "token appears in plaintext")
        check(token.encode("utf-16-le") not in raw, "token appears in plaintext UTF-16")
        check(core.save_token(token), "save_token returned false")
        check(Path(core._token_store().path).exists(), "token file missing after save")
        check(core.load_token() == token, "saved token did not load back")
        me = core.get_client().me()
        return {"loadedFromDpapi": True, "saveRoundTrip": True, "plaintextFound": False, "user": me.get("username")}

    def step_main_menu(self):
        import globalPlugins.gitflicForNVDA as addon

        dialog = addon.MainMenuDialog(gui.mainFrame)
        try:
            labels = [label for label, _action in dialog.entries]
            check("Мои проекты" in labels, labels)
            check("Открыть проект, задачу или ссылку" in labels, labels)
            return {"title": dialog.GetTitle(), "entries": labels, "firstSelected": dialog.listbox.GetSelection()}
        finally:
            dialog.Destroy()

    def step_project_dialog(self):
        from globalPlugins.gitflicForNVDA.core import get_client
        from globalPlugins.gitflicForNVDA.projects import ProjectBrowserDialog

        project_ref = required("GITFLIC_SELFTEST_PROJECT", SAMPLE_PROJECT)
        project = get_client().project(project_ref)
        dialog = ProjectBrowserDialog(gui.mainFrame, project, SAMPLE_BRANCH)

        def inspect(d):
            labels = list(d.listbox.GetStrings())
            check(any(label == os.environ.get("GITFLIC_SELFTEST_DIR_LABEL", "Папка: docs") for label in labels), labels)
            check(any(label == os.environ.get("GITFLIC_SELFTEST_FILE_LABEL", "Файл: README.md") for label in labels), labels)
            return {"title": d.GetTitle(), "info": d.infoLabel.GetLabel(), "labels": labels[:8], "count": len(labels), "selected": d.selected().get("path")}

        return self._dialog("project_dialog", dialog, lambda d: not d._loading and bool(d.items), inspect)

    def step_file_text(self):
        from globalPlugins.gitflicForNVDA.projects import FileViewerDialog

        project_ref = required("GITFLIC_SELFTEST_PROJECT", SAMPLE_PROJECT)
        dialog = FileViewerDialog(gui.mainFrame, project_ref, SAMPLE_BRANCH, SAMPLE_TEXT_PATH)

        def inspect(d):
            check(d.loaded_text and d.loaded_text.strip(), "text content not loaded")
            if SAMPLE_TEXT_CONTAINS:
                check(SAMPLE_TEXT_CONTAINS in d.loaded_text, "expected text fragment not found")
            d._search_term = SAMPLE_SEARCH_TERM
            d._search_pos = 0
            d._find_next()
            selected = d.text.GetStringSelection()
            check(selected.lower() == SAMPLE_SEARCH_TERM.lower(), f"wrong search selection: {selected!r}")
            return {
                "title": d.GetTitle(),
                "encoding": d.encoding,
                "truncated": d.truncated,
                "textStart": d.text.GetValue()[:300],
                "searchFound": selected,
                "copyEnabled": d._copy_button.IsEnabled(),
                "saveEnabled": d._save_button.IsEnabled(),
            }

        return self._dialog("file_text", dialog, lambda d: d.loaded_text is not None, inspect)

    def step_file_binary(self):
        from globalPlugins.gitflicForNVDA.projects import FileViewerDialog

        project_ref = required("GITFLIC_SELFTEST_PROJECT", SAMPLE_PROJECT)
        binary_path = required("GITFLIC_SELFTEST_BINARY_PATH", SAMPLE_BINARY_PATH)
        dialog = FileViewerDialog(gui.mainFrame, project_ref, SAMPLE_BRANCH, binary_path)

        def inspect(d):
            value = d.text.GetValue()
            check("двоичный файл" in value.lower(), value[:300])
            check(d.binary is True, "binary flag is not set")
            return {"title": d.GetTitle(), "binary": d.binary, "saveEnabled": d._save_button.IsEnabled(), "text": value[:260]}

        return self._dialog("file_binary", dialog, lambda d: d.binary, inspect)

    def step_issues_list(self):
        from globalPlugins.gitflicForNVDA.issues import IssuesDialog
        import json as _json

        info = _json.loads((FIXTURES / "test_project.json").read_text(encoding="utf-8"))
        full = info["owner"] + "/" + info["alias"]
        dialog = IssuesDialog(gui.mainFrame, full)

        def inspect(d):
            labels = list(d.listbox.GetStrings())
            check(any("Проверка задачи" in label for label in labels), labels)
            check(len(d._choice_controls) == 1, "status filter missing")
            return {"title": d.GetTitle(), "labels": labels, "filter": d._choice_controls[0].GetString(d._choice_controls[0].GetSelection())}

        return self._dialog("issues_list", dialog, lambda d: not d._loading and bool(d.items), inspect)

    def step_issue_dialog(self):
        from globalPlugins.gitflicForNVDA.issues import IssueDialog
        import json as _json

        info = _json.loads((FIXTURES / "test_project.json").read_text(encoding="utf-8"))
        full = info["owner"] + "/" + info["alias"]
        dialog = IssueDialog(gui.mainFrame, full, 1)

        def inspect(d):
            value = d.text.GetValue()
            check("Задача №1" in value and "Комментарии (1)" in value, value[:500])
            check("Первый тестовый комментарий" in value, value[:500])
            return {"title": d.GetTitle(), "textStart": value[:700], "buttons": [label for label, _button in d.buttons]}

        return self._dialog("issue_dialog", dialog, lambda d: d.issue is not None and d.text.GetValue() != "Загрузка задачи…", inspect)

    def step_merge_requests_list(self):
        from globalPlugins.gitflicForNVDA.merge_requests import MergeRequestsDialog
        import json as _json

        info = _json.loads((FIXTURES / "test_fork.json").read_text(encoding="utf-8"))
        full = info["owner"] + "/" + info["alias"]
        dialog = MergeRequestsDialog(gui.mainFrame, full)

        def inspect(d):
            labels = list(d.listbox.GetStrings())
            check(bool(labels), "no merge requests")
            return {"title": d.GetTitle(), "totalOnPage": len(labels), "labels": labels}

        return self._dialog("merge_requests_list", dialog, lambda d: not d._loading and bool(d.items), inspect)

    def step_merge_request_dialog(self):
        from globalPlugins.gitflicForNVDA.merge_requests import MergeRequestDialog
        import json as _json

        info = _json.loads((FIXTURES / "test_fork.json").read_text(encoding="utf-8"))
        full = info["owner"] + "/" + info["alias"]
        dialog = MergeRequestDialog(gui.mainFrame, full, 3)

        def inspect(d):
            value = d.text.GetValue()
            check("Запрос на слияние №3" in value, value[:300])
            check("Проверка комментария из дополнения" in value, "added comment is missing")
            check("Добавлено:" in value and "Удалено:" in value and "Контекст:" in value, "expanded diff is missing")
            return {"title": d.GetTitle(), "length": len(value), "textStart": value[:900], "mergeButtonEnabled": d._merge_button.IsEnabled(), "closeButtonEnabled": d._close_button.IsEnabled(), "diffLines": value.count("Добавлено:") + value.count("Удалено:") + value.count("Контекст:")}

        return self._dialog("merge_request_dialog", dialog, lambda d: d.mr is not None and d.text.GetValue() != "Загрузка запроса на слияние…", inspect, timeout=40.0)

    def step_cleanup_token(self):
        from globalPlugins.gitflicForNVDA import core

        check(core.delete_token(), "could not delete token")
        check(core.load_token() == "", "token still loaded")
        return {"deleted": True}


class _AsyncStarted(Exception):
    pass
