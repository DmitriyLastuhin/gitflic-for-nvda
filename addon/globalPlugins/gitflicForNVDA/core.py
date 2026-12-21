# GitFlic for NVDA
# Portions of the dialog, thread, clipboard and DPAPI helpers are adapted from
# githubForNVDA 1.3.1, Copyright (C) 2025-2026 Mahadeesh and contributors.
# This file is covered by the GNU General Public License, version 2.
# See the file LICENSE for more details.

"""NVDA-facing helpers: secure token storage, background work and wx windows."""

from __future__ import annotations

import base64
import ctypes
from dataclasses import dataclass
import os
import re
import threading
import webbrowser
import wx

import addonHandler
import api as nvdaApi
import config
import globalVars
import gui
import queueHandler
import ui
from concurrent.futures import ThreadPoolExecutor
from logHandler import log

from .api import ApiError, GitFlicClient, friendly_http_error


addonHandler.initTranslation()


SECTION = "gitflicForNVDA"
CONFIG_SPEC = {
    "itemsPerPage": "integer(min=10, max=100, default=30)",
    "wrapFileText": "boolean(default=False)",
}
DEFAULTS = {"itemsPerPage": 30, "wrapFileText": False}


def register_prefs() -> None:
    config.conf.spec[SECTION] = CONFIG_SPEC


def get_pref(key: str):
    try:
        return config.conf[SECTION][key]
    except Exception:
        return DEFAULTS[key]


def set_pref(key: str, value) -> None:
    try:
        config.conf[SECTION][key] = value
    except Exception:
        log.error("GitFlic for NVDA: could not save setting %s", key, exc_info=True)


def items_per_page() -> int:
    try:
        return max(10, min(100, int(get_pref("itemsPerPage"))))
    except (TypeError, ValueError):
        return DEFAULTS["itemsPerPage"]


PAD = 5

# ----------------------------------------------------------------------
# Encrypted token storage (Windows DPAPI, current Windows user)
# ----------------------------------------------------------------------

_CRYPTPROTECT_UI_FORBIDDEN = 0x1


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


_dlls = {}


def _windll(name):
    if name not in _dlls:
        _dlls[name] = ctypes.WinDLL(name, use_last_error=True)
    return _dlls[name]


def _dpapi(data: bytes, protect: bool) -> bytes:
    crypt32 = _windll("crypt32")
    kernel32 = _windll("kernel32")
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    blob_pointer = ctypes.POINTER(_DataBlob)
    if protect:
        function = crypt32.CryptProtectData
        function.argtypes = [
            blob_pointer, ctypes.c_wchar_p, blob_pointer, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_uint32, blob_pointer,
        ]
    else:
        function = crypt32.CryptUnprotectData
        function.argtypes = [
            blob_pointer, ctypes.c_void_p, blob_pointer, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_uint32, blob_pointer,
        ]
    function.restype = ctypes.c_int
    buffer = ctypes.create_string_buffer(data, len(data))
    source = _DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    target = _DataBlob()
    if not function(
        ctypes.byref(source), None, None, None, None, _CRYPTPROTECT_UI_FORBIDDEN, ctypes.byref(target)
    ):
        raise OSError(ctypes.get_last_error(), "Windows data protection call failed")
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(target.pbData, ctypes.c_void_p))


class TokenStore:
    """Load, save and delete the token for the current Windows user."""

    def __init__(self, directory: str):
        self.path = os.path.join(directory, "gf_token.dat")
        self._cache: str | None = None
        self._lock = threading.RLock()
        self._warned = False

    def load(self) -> str:
        with self._lock:
            if self._cache is not None:
                return self._cache
            token = ""
            try:
                if os.path.exists(self.path):
                    with open(self.path, "r", encoding="ascii") as stream:
                        raw = base64.b64decode(stream.read().strip())
                    token = _dpapi(raw, False).decode("utf-8").strip()
            except Exception:
                if not self._warned:
                    self._warned = True
                    log.error("GitFlic for NVDA: could not read the stored token", exc_info=True)
                return ""
            self._cache = token
            return token

    def save(self, token: str) -> bool:
        token = str(token or "").strip()
        if not token:
            return False
        with self._lock:
            try:
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                encrypted = _dpapi(token.encode("utf-8"), True)
                temporary = self.path + ".tmp"
                with open(temporary, "w", encoding="ascii") as stream:
                    stream.write(base64.b64encode(encrypted).decode("ascii"))
                os.replace(temporary, self.path)
                self._cache = token
                self._warned = False
                return True
            except Exception:
                log.error("GitFlic for NVDA: could not save the token", exc_info=True)
                return False

    def delete(self) -> bool:
        with self._lock:
            try:
                if os.path.exists(self.path):
                    os.remove(self.path)
                self._cache = ""
                return True
            except OSError:
                log.error("GitFlic for NVDA: could not delete the stored token", exc_info=True)
                self._cache = None
                return False


_FOLDER = "gitflic_for_nvda"
_store: TokenStore | None = None


def config_dir() -> str:
    path = os.path.join(globalVars.appArgs.configPath, _FOLDER)
    try:
        os.makedirs(path, exist_ok=True)
    except OSError:
        log.error("GitFlic for NVDA: cannot create %s", path, exc_info=True)
    return path


def _token_store() -> TokenStore:
    global _store
    if _store is None:
        _store = TokenStore(config_dir())
    return _store


def load_token() -> str:
    return _token_store().load()


def save_token(token: str) -> bool:
    return _token_store().save(token)


def delete_token() -> bool:
    return _token_store().delete()


def has_token() -> bool:
    return bool(load_token())


def get_client() -> GitFlicClient:
    token = load_token()
    if not token:
        raise ApiError("API-токен GitFlic не сохранён. Откройте настройки GitFlic для NVDA и введите токен.")
    return GitFlicClient(token=token)


def require_token(parent=None) -> str:
    token = load_token()
    if not token:
        inform(
            parent,
            "Сначала сохраните API-токен GitFlic. Откройте меню NVDA, «Параметры», «Настройки», "
            "раздел «GitFlic для NVDA» и вставьте токен.",
            "Нужен API-токен GitFlic",
        )
    return token


# ----------------------------------------------------------------------
# Background work and small UI utilities
# ----------------------------------------------------------------------

@dataclass
class Outcome:
    ok: bool
    value: object = None
    error: BaseException | None = None


_executor: ThreadPoolExecutor | None = None
_executor_lock = threading.Lock()


def _pool() -> ThreadPoolExecutor:
    global _executor
    with _executor_lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(max_workers=6, thread_name_prefix="gitflicForNVDA")
        return _executor


def shutdown() -> None:
    global _executor
    with _executor_lock:
        pool, _executor = _executor, None
    if pool is not None:
        pool.shutdown(wait=False, cancel_futures=True)


def say(message: str) -> None:
    """Speak from any thread through NVDA's normal message queue."""
    try:
        queueHandler.queueFunction(queueHandler.eventQueue, ui.message, message)
    except Exception:
        log.debugWarning("GitFlic for NVDA: say() failed", exc_info=True)


def _deliver(callback, outcome: Outcome) -> None:
    try:
        callback(outcome)
    except RuntimeError as error:
        if "deleted" not in str(error).lower():
            log.error("GitFlic for NVDA: callback failed", exc_info=True)
    except Exception:
        log.error("GitFlic for NVDA: callback failed", exc_info=True)


def run_async(func, callback=None) -> None:
    """Run func() on a worker thread and deliver an Outcome on the GUI thread."""

    def worker() -> None:
        try:
            outcome = Outcome(True, value=func())
        except (ApiError, ValueError) as error:
            outcome = Outcome(False, error=error)
        except Exception as error:  # noqa: BLE001 - must never crash a worker
            log.error("GitFlic for NVDA: background task failed", exc_info=True)
            outcome = Outcome(
                False,
                error=ApiError("Произошла непредвиденная ошибка. Подробности записаны в журнал NVDA."),
            )
        if callback is not None:
            try:
                wx.CallAfter(_deliver, callback, outcome)
            except Exception:
                log.debugWarning("GitFlic for NVDA: could not schedule callback", exc_info=True)

    try:
        _pool().submit(worker)
    except RuntimeError:
        log.debugWarning("GitFlic for NVDA: worker pool is shut down")


def open_url(url: str) -> None:
    if url and str(url).lower().startswith(("https://", "http://")):
        webbrowser.open(url)
        say("Открываю в браузере.")
    else:
        say("Нет веб-адреса для открытия.")


def copy_to_clipboard(text: str, message: str | None = None) -> None:
    try:
        if nvdaApi.copyToClip(str(text)) is False:
            ui.message("Не удалось скопировать в буфер обмена.")
        else:
            ui.message(message or "Скопировано в буфер обмена.")
    except Exception as error:
        ui.message(f"Не удалось скопировать: {error}")


def get_clipboard_text() -> str:
    try:
        text = nvdaApi.getClipData()
        if isinstance(text, str):
            return text
    except Exception:
        log.debugWarning("GitFlic for NVDA: NVDA clipboard read failed", exc_info=True)
    text = ""
    try:
        if wx.TheClipboard.Open():
            try:
                data = wx.TextDataObject()
                if wx.TheClipboard.GetData(data):
                    text = data.GetText()
            finally:
                wx.TheClipboard.Close()
    except Exception:
        log.debugWarning("GitFlic for NVDA: clipboard read failed", exc_info=True)
    return text


def confirm(parent, message: str, title: str | None = None, warning: bool = False, default_no: bool = False) -> bool:
    style = wx.YES_NO | (wx.ICON_WARNING if warning else wx.ICON_QUESTION)
    if default_no:
        style |= wx.NO_DEFAULT
    return wx.MessageBox(message, title or "Подтвердите действие", style, parent) == wx.YES


def inform(parent, message: str, title: str | None = None, warning: bool = False) -> None:
    flags = wx.OK | (wx.ICON_WARNING if warning else wx.ICON_INFORMATION)
    wx.MessageBox(message, title or "GitFlic для NVDA", flags, parent)


def ask_choice(parent, title: str, message: str, options, selection: int = 0) -> int | None:
    options = list(options)
    if not options:
        return None
    dialog = wx.SingleChoiceDialog(parent, message, title, options)
    try:
        if 0 <= selection < len(options):
            dialog.SetSelection(selection)
        if dialog.ShowModal() == wx.ID_OK:
            return dialog.GetSelection()
    finally:
        dialog.Destroy()
    return None


def safe_filename(name: str) -> str:
    reserved = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", str(name)).strip(" .")
    if not name:
        return "download"
    if name.split(".")[0].upper() in reserved:
        name = "_" + name
    return name


def unique_path(folder: str, name: str) -> str:
    base, ext = os.path.splitext(name)
    path = os.path.join(folder, name)
    number = 1
    while os.path.exists(path):
        path = os.path.join(folder, f"{base} ({number}){ext}")
        number += 1
    return path


def downloads_dir() -> str:
    folder = os.path.join(os.path.expanduser("~"), "Downloads")
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError:
        folder = os.path.expanduser("~")
    return folder


def make_label(parent, text: str, wrap: int = 0):
    label = wx.StaticText(parent, label=text)
    if wrap and len(text) > 70:
        label.Wrap(wrap)
    return label


# ----------------------------------------------------------------------
# Accessible dialogs
# ----------------------------------------------------------------------

_open_modals = 0


def open_window_count() -> int:
    return _open_modals


def show_modal(dialog):
    global _open_modals
    _open_modals += 1
    top_level = dialog.GetParent() is gui.mainFrame
    if top_level:
        gui.mainFrame.prePopup()
    try:
        return dialog.ShowModal()
    finally:
        _open_modals -= 1
        if top_level:
            gui.mainFrame.postPopup()
        try:
            dialog.Destroy()
        except RuntimeError:
            pass


class AccessibleDialog(wx.Dialog):
    """Base window: Escape cancels, Enter in lists runs the primary action."""

    def __init__(self, parent, title: str, size=wx.DefaultSize, resizable: bool = True):
        style = wx.DEFAULT_DIALOG_STYLE | (wx.RESIZE_BORDER if resizable else 0)
        super().__init__(parent, title=title, size=size, style=style)
        self._dead = False
        self._close_approved = False
        self.Bind(wx.EVT_WINDOW_DESTROY, self._on_destroy)
        self.Bind(wx.EVT_CLOSE, self._on_close_window)
        self.Bind(wx.EVT_BUTTON, self._on_cancel_button, id=wx.ID_CANCEL)
        self.Bind(wx.EVT_CHAR_HOOK, self._on_char_hook)

    def _on_char_hook(self, event):
        code = event.GetKeyCode()
        focus = wx.Window.FindFocus()
        if isinstance(focus, wx.ListBox) and not event.HasModifiers():
            if self.IsDescendant(focus) if hasattr(self, "IsDescendant") else True:
                if code in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
                    action = getattr(focus, "enter_action", None)
                    if action:
                        action()
                        return
        event.Skip()

    def _on_destroy(self, event):
        if event.GetEventObject() is self:
            self._dead = True
        event.Skip()

    @property
    def alive(self) -> bool:
        return not self._dead

    def can_close(self) -> bool:
        return True

    def _may_close(self) -> bool:
        if self._close_approved:
            return True
        self._close_approved = bool(self.can_close())
        return self._close_approved

    def request_close(self) -> None:
        if self._may_close():
            self.EndModal(wx.ID_CANCEL)
        else:
            self._close_approved = False

    def _on_close_window(self, event):
        if event.CanVeto() and not self._may_close():
            self._close_approved = False
            event.Veto()
            return
        event.Skip()

    def _on_cancel_button(self, event):
        self.request_close()

    def run(self, work, done=None) -> None:
        def guarded(outcome):
            if not self._dead:
                done(outcome)

        run_async(work, guarded if done is not None else None)

    def layout(self, sizer, fit: bool = False, focus=None) -> None:
        if fit:
            self.SetSizerAndFit(sizer)
        else:
            self.SetSizer(sizer)
        self.Centre()
        if focus is not None:
            focus.SetFocus()

    def close_button(self, label: str = "Закрыть"):
        return wx.Button(self, wx.ID_CANCEL, label)

    def add_button(self, row, label: str, handler, flags=wx.ALL, border: int = 3):
        button = wx.Button(self, label=label)
        button.Bind(wx.EVT_BUTTON, handler)
        row.Add(button, 0, flags, border)
        return button

    def popup_menu(self, entries, position=None) -> None:
        menu = self._build_menu(entries)
        try:
            if position is None:
                self.PopupMenu(menu)
            else:
                self.PopupMenu(menu, position)
        finally:
            menu.Destroy()

    def _build_menu(self, entries):
        menu = wx.Menu()
        for entry in entries:
            if entry is None:
                menu.AppendSeparator()
                continue
            label, handler = entry[0], entry[1]
            if isinstance(handler, (list, tuple)):
                menu.AppendSubMenu(self._build_menu(handler), label)
                continue
            item = menu.Append(wx.ID_ANY, label)
            menu.Bind(wx.EVT_MENU, lambda event, h=handler: wx.CallAfter(h), item)
        return menu


class TextViewDialog(AccessibleDialog):
    """Read-only multiline text; focus starts in the text so arrows read it."""

    def __init__(self, parent, title: str, text: str = "", buttons=None, label: str | None = None,
                 wrap: bool = True, size=(760, 580)):
        super().__init__(parent, title, size)
        sizer = wx.BoxSizer(wx.VERTICAL)
        sizer.Add(wx.StaticText(self, label=label or "Содержимое:"), 0, wx.ALL, PAD)
        style = wx.TE_MULTILINE | wx.TE_READONLY | (wx.TE_BESTWRAP if wrap else wx.TE_DONTWRAP | wx.HSCROLL)
        self.text = wx.TextCtrl(self, value=text, style=style)
        sizer.Add(self.text, 1, wx.EXPAND | wx.ALL, PAD)
        row = wx.WrapSizer(wx.HORIZONTAL)
        self.buttons: list[tuple[str, wx.Button]] = []
        for button_label, handler in buttons or []:
            button = wx.Button(self, label=button_label)
            button.Bind(wx.EVT_BUTTON, lambda event, h=handler: h(self))
            row.Add(button, 0, wx.ALL, 3)
            self.buttons.append((button_label, button))
        row.Add(self.close_button(), 0, wx.ALL, 3)
        sizer.Add(row, 0, wx.ALIGN_CENTER)
        self.layout(sizer, focus=self.text)
        self.text.SetInsertionPoint(0)

    def set_text(self, text: str) -> None:
        self.text.SetValue(text)
        self.text.SetInsertionPoint(0)

    def button(self, label: str):
        for text, button in self.buttons:
            if text == label:
                return button
        return None


class FormDialog(AccessibleDialog):
    """A labelled form. Fields are (label, key, multiline, default, required)."""

    def __init__(self, parent, title: str, fields, choices=(), ok_label: str | None = None, intro: str = ""):
        super().__init__(parent, title, (600, -1))
        self.values: dict = {}
        self._controls: dict = {}
        self._required: dict = {}
        sizer = wx.BoxSizer(wx.VERTICAL)
        if intro:
            sizer.Add(make_label(self, intro, wrap=560), 0, wx.ALL, PAD)
        for field in fields:
            label, key = field[0], field[1]
            multiline = field[2] if len(field) > 2 else False
            default = field[3] if len(field) > 3 else ""
            required = field[4] if len(field) > 4 else False
            sizer.Add(make_label(self, label, wrap=560), 0, wx.LEFT | wx.TOP, PAD)
            control = wx.TextCtrl(
                self,
                value=default or "",
                style=(wx.TE_MULTILINE | wx.TE_BESTWRAP) if multiline else 0,
                size=(560 if multiline else -1, 200 if multiline else -1),
            )
            sizer.Add(control, 1 if multiline else 0, wx.EXPAND | wx.ALL, PAD)
            self._controls[key] = control
            self._required[key] = (required, label)
        for choice in choices:
            label, key, options = choice[0], choice[1], choice[2]
            selected = choice[3] if len(choice) > 3 else 0
            sizer.Add(make_label(self, label), 0, wx.LEFT | wx.TOP, PAD)
            control = wx.Choice(self, choices=list(options))
            control.SetSelection(selected if 0 <= selected < len(options) else 0)
            sizer.Add(control, 0, wx.ALL, PAD)
            self._controls[key] = control
        row = wx.BoxSizer(wx.HORIZONTAL)
        ok = wx.Button(self, wx.ID_OK, ok_label or "ОК")
        ok.SetDefault()
        ok.Bind(wx.EVT_BUTTON, self._on_ok)
        row.Add(ok, 0, wx.ALL, PAD)
        row.Add(wx.Button(self, wx.ID_CANCEL, "Отмена"), 0, wx.ALL, PAD)
        sizer.Add(row, 0, wx.ALIGN_RIGHT)
        self.Bind(wx.EVT_CHAR_HOOK, self._on_char_hook)
        first_key = fields[0][1] if fields else None
        super().layout(sizer, fit=True, focus=self._controls.get(first_key))
        self.SetMinSize((600, -1))
        if self.GetSize().GetWidth() < 600:
            self.SetSize((600, self.GetSize().GetHeight()))
            self.Centre()

    def _on_char_hook(self, event):
        if event.ControlDown() and event.GetKeyCode() in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            self._on_ok(None)
        else:
            event.Skip()

    def validate(self) -> bool:
        for key, control in self._controls.items():
            value = control.GetSelection() if isinstance(control, wx.Choice) else control.GetValue()
            required, label = self._required.get(key, (False, key))
            if required and not str(value).strip():
                name = label.strip().rstrip(":").strip()
                ui.message(f"Поле «{name}» обязательно для заполнения.")
                control.SetFocus()
                return False
        return True

    def collect_values(self) -> dict:
        values = {}
        for key, control in self._controls.items():
            if isinstance(control, wx.Choice):
                values[key] = control.GetSelection()
            else:
                values[key] = control.GetValue()
        return values

    def _on_ok(self, event):
        if not self.validate():
            return
        self.values = self.collect_values()
        self.EndModal(wx.ID_OK)


def ask_form(parent, title: str, fields, **kwargs) -> dict | None:
    dialog = FormDialog(parent, title, fields, **kwargs)
    try:
        if dialog.ShowModal() == wx.ID_OK:
            return dialog.values
    finally:
        dialog.Destroy()
    return None


def prompt_text(parent, title: str, label: str, value: str = "", multiline: bool = False) -> str | None:
    values = ask_form(parent, title, [(label, "value", multiline, value)])
    return None if values is None else values["value"]


class PagedListDialog(AccessibleDialog):
    """A list loaded page by page, with Ctrl+F filtering and keyboard actions.

    fetch(page, selections) -> gitflic api Page. Page numbering starts at 1.
    actions: (label, handler(dialog, item), needs_item=True). Enter opens the
    first action. The Applications key shows every action.
    """

    def __init__(self, parent, title: str, fetch, label, actions, empty: str | None = None,
                 choices=None, info: str = "", size=(800, 620)):
        super().__init__(parent, title, size)
        self.fetch = fetch
        self.label_fn = label
        self.actions = actions
        self.empty = empty or "Ничего не найдено."
        self.page, self.items, self.shown = 1, [], []
        self.has_next = False
        self._labels: list[str] = []
        self._shown_labels: list[str] = []
        self._request = 0
        self._keep = None
        self._filter_timer = None
        self._choice_controls: list[wx.Choice] = []
        self._loading = False
        self._info_text = info

        sizer = wx.BoxSizer(wx.VERTICAL)
        self.infoLabel = None
        if info:
            self.infoLabel = make_label(self, info, wrap=720)
            sizer.Add(self.infoLabel, 0, wx.ALL, PAD)
        for choice_label, options in choices or []:
            row = wx.BoxSizer(wx.HORIZONTAL)
            row.Add(wx.StaticText(self, label=choice_label), 0, wx.ALIGN_CENTER_VERTICAL | wx.ALL, PAD)
            control = wx.Choice(self, choices=list(options))
            control.SetSelection(0)
            control.Bind(wx.EVT_CHOICE, lambda event: self.load(1))
            row.Add(control, 0, wx.ALL, PAD)
            sizer.Add(row, 0)
            self._choice_controls.append(control)
        filter_row = wx.BoxSizer(wx.HORIZONTAL)
        filter_row.Add(wx.StaticText(self, label="Фильтр по этой странице:"), 0,
                       wx.ALIGN_CENTER_VERTICAL | wx.ALL, PAD)
        self.filter = wx.TextCtrl(self)
        self.filter.Bind(wx.EVT_TEXT, self._on_filter_text)
        filter_row.Add(self.filter, 1, wx.ALL, PAD)
        sizer.Add(filter_row, 0, wx.EXPAND)
        sizer.Add(wx.StaticText(self, label="Элементы:"), 0, wx.LEFT, PAD)
        self.listbox = wx.ListBox(self)
        self.listbox.Bind(wx.EVT_LISTBOX_DCLICK, lambda event: self.run_default())
        self.listbox.Bind(wx.EVT_LISTBOX, self._on_selection_changed)
        self.listbox.enter_action = self.run_default
        self.listbox.Bind(wx.EVT_KEY_DOWN, self._on_key)
        self.listbox.Bind(wx.EVT_CONTEXT_MENU, self._on_context_menu)
        sizer.Add(self.listbox, 1, wx.EXPAND | wx.ALL, PAD)

        row = wx.WrapSizer(wx.HORIZONTAL)
        for action in actions:
            if action[0] == "Открыть":
                continue  # Enter, double-click or the first item in Applications menu
            self.add_button(row, action[0], lambda event, a=action: self.run_action(a))
        self.btn_prev = self.add_button(row, "Предыдущая страница", lambda event: self.load(self.page - 1))
        self.btn_next = self.add_button(row, "Следующая страница", lambda event: self.load(self.page + 1))
        self.add_button(row, "Обновить", lambda event: self.load(self.page))
        row.Add(self.close_button(), 0, wx.ALL, 3)
        sizer.Add(row, 0, wx.ALIGN_CENTER)
        self.layout(sizer)
        self._update_paging()
        self.load(1)

    def set_info(self, text: str) -> None:
        self._info_text = text
        if self.infoLabel is not None and self.alive:
            self.infoLabel.SetLabel(text)
            try:
                self.infoLabel.Wrap(720)
            except Exception:
                pass
            self.Layout()

    def selections(self) -> list[int]:
        return [control.GetSelection() for control in self._choice_controls]

    def selected(self):
        index = self.listbox.GetSelection()
        return self.shown[index] if 0 <= index < len(self.shown) else None

    def _on_key(self, event):
        code = event.GetKeyCode()
        if code in (wx.WXK_RETURN, wx.WXK_NUMPAD_ENTER):
            self.run_default()
        elif code == wx.WXK_F5:
            self.load(self.page)
        elif code == ord("F") and event.ControlDown():
            self.filter.SetFocus()
        else:
            event.Skip()

    def _on_selection_changed(self, event):
        event.Skip()

    def _on_context_menu(self, event):
        entries = [(action[0], lambda a=action: self.run_action(a)) for action in self.actions]
        if entries:
            self.popup_menu(entries)

    def run_default(self) -> None:
        if self.actions:
            self.run_action(self.actions[0])

    def run_action(self, action) -> None:
        needs_item = action[2] if len(action) > 2 else True
        item = self.selected()
        if needs_item and item is None:
            ui.message("Сначала выберите элемент списка.")
            return
        action[1](self, item)

    def _update_paging(self) -> None:
        self.btn_prev.Enable(self.page > 1 and not self._loading)
        self.btn_next.Enable(self.has_next and not self._loading)

    def _on_filter_text(self, event):
        self.apply_filter()
        if self._filter_timer is not None:
            self._filter_timer.Stop()
        self._filter_timer = wx.CallLater(700, self._announce_filter)

    def _announce_filter(self):
        if self.alive:
            ui.message(f"Совпадений: {len(self.shown)}.")

    def apply_filter(self) -> None:
        words = self.filter.GetValue().lower().split()
        pairs = [
            (item, label)
            for item, label in zip(self.items, self._labels)
            if all(word in label.lower() for word in words)
        ]
        self.shown = [pair[0] for pair in pairs]
        self._shown_labels = [pair[1] for pair in pairs]
        self.listbox.Set(self._shown_labels)
        index = 0
        if self._keep in self._shown_labels:
            index = self._shown_labels.index(self._keep)
        self._keep = None
        if self.shown:
            self.listbox.SetSelection(index)

    def load(self, page: int | None = None, keep_focus: bool = False) -> None:
        page = self.page if page is None else page
        if page < 1:
            return
        self._request += 1
        request = self._request
        if page == self.page:
            item = self.selected()
            self._keep = self.label_fn(item) if item is not None else None
        else:
            self._keep = None
        self._loading = True
        self._update_paging()
        ui.message("Загрузка…")
        selections = self.selections()

        def done(outcome: Outcome) -> None:
            if request != self._request:
                return
            self._loading = False
            if not outcome.ok:
                ui.message(str(outcome.error or "Не удалось загрузить список."))
                self._update_paging()
                return
            value = outcome.value
            self.items = list(getattr(value, "items", []) or [])
            self._labels = [self.label_fn(item) for item in self.items]
            self.page = page
            self.has_next = bool(getattr(value, "has_next", False))
            self.filter.ChangeValue("")
            self.apply_filter()
            self._update_paging()
            if self.items:
                ui.message(f"Страница {page}. Элементов: {len(self.items)}.")
                if not keep_focus:
                    self.listbox.SetFocus()
            else:
                ui.message(self.empty)
                if not keep_focus:
                    self.listbox.SetFocus()

        self.run(lambda: self.fetch(page, selections), done)

    def reload(self) -> None:
        self.load(self.page)
