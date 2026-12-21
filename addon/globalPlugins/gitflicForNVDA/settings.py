# GitFlic for NVDA — NVDA Settings category.
# Token controls follow the approach of githubForNVDA by Mahadeesh and contributors (GPL v2).

"""The GitFlic for NVDA page inside NVDA's Settings dialog."""

from __future__ import annotations

import wx
from gui import guiHelper
from gui.settingsDialogs import SettingsPanel
import ui

from .api import GitFlicClient
from .core import (
    items_per_page,
    load_token,
    run_async,
    say,
    save_token,
    delete_token,
    set_pref,
    get_pref,
)


class GitFlicSettingsPanel(SettingsPanel):
    # Translators: name of the add-on settings category.
    title = "GitFlic для NVDA"

    def makeSettings(self, settingsSizer):
        helper = guiHelper.BoxSizerHelper(self, sizer=settingsSizer)
        intro = (
            "API-токен создаётся в вашем профиле на gitflic.ru в разделе «API-токены». "
            "Нужен именно API-токен, а не транспортный токен для Git. Токен хранится зашифрованным "
            "для вашей учётной записи Windows и отправляется только на api.gitflic.ru."
        )
        label = wx.StaticText(self, label=intro)
        label.Wrap(680)
        helper.addItem(label)
        self._makeTokenControls(helper)
        self.perPage = helper.addLabeledControl(
            "Элементов на странице списка:", wx.SpinCtrl, min=10, max=100, initial=items_per_page()
        )
        self.wrap = helper.addItem(wx.CheckBox(self, label="Переносить длинные строки при просмотре файлов"))
        self.wrap.SetValue(bool(get_pref("wrapFileText")))

    def _makeTokenControls(self, helper):
        # Two boxes take turns: a real password box hides the token from NVDA,
        # while the normal box is shown only when the user ticks the checkbox.
        self._savedToken = load_token()
        token = self._savedToken
        self.tokenLabel = wx.StaticText(self, label="API-токен GitFlic:")
        self.tokenHidden = wx.TextCtrl(self, value=token, style=wx.TE_PASSWORD)
        self.tokenShown = wx.TextCtrl(self, value=token)
        self.tokenHidden.SetMinSize((420, -1))
        self.tokenShown.SetMinSize((420, -1))
        self.tokenShown.Hide()
        self.tokenHidden.Bind(wx.EVT_TEXT, self._onTokenText)
        self.tokenShown.Bind(wx.EVT_TEXT, self._onTokenText)
        helper.addItem(self.tokenLabel)
        self._tokenBoxes = wx.BoxSizer(wx.VERTICAL)
        self._tokenBoxes.Add(self.tokenHidden, 0, wx.EXPAND)
        self._tokenBoxes.Add(self.tokenShown, 0, wx.EXPAND)
        self._tokenBoxes.Hide(self.tokenShown)
        helper.addItem(self._tokenBoxes)
        self.showToken = helper.addItem(wx.CheckBox(self, label="Показывать API-токен"))
        self.showToken.Bind(wx.EVT_CHECKBOX, self.onShowToken)
        self.testToken = wx.Button(self, label="Проверить API-токен")
        self.testToken.Bind(wx.EVT_BUTTON, self.onTestToken)
        helper.addItem(self.testToken)

    def _currentTokenBox(self):
        return self.tokenShown if self.showToken.GetValue() else self.tokenHidden

    def _tokenValue(self) -> str:
        return self._currentTokenBox().GetValue().strip()

    def _onTokenText(self, event):
        source = event.GetEventObject()
        other = self.tokenShown if source is self.tokenHidden else self.tokenHidden
        if other.GetValue() != source.GetValue():
            other.ChangeValue(source.GetValue())
        event.Skip()

    def onShowToken(self, event):
        show = self.showToken.GetValue()
        old, new = (self.tokenHidden, self.tokenShown) if show else (self.tokenShown, self.tokenHidden)
        new.ChangeValue(old.GetValue())
        self._tokenBoxes.Hide(old)
        self._tokenBoxes.Show(new)
        self._tokenBoxes.Layout()
        self.Layout()
        # Focus deliberately stays on the checkbox.

    def onTestToken(self, event):
        """Check the token currently in the box without saving it."""
        token = self._tokenValue()
        if not token:
            ui.message("Вставьте API-токен GitFlic.")
            self._currentTokenBox().SetFocus()
            return
        ui.message("Проверяю API-токен…")
        self.testToken.Disable()

        def work():
            return GitFlicClient(token).me()

        def done(outcome):
            try:
                self.testToken.Enable()
                self.testToken.SetFocus()
            except RuntimeError:
                return
            if outcome.ok and isinstance(outcome.value, dict):
                user = outcome.value
                name = str(user.get("fullName") or user.get("username") or "пользователь GitFlic").strip()
                message = f"Токен работает. GitFlic узнал пользователя: {name}."
                if token != self._savedToken:
                    message += "\n\nЧтобы сохранить токен, нажмите «ОК» или «Применить» в настройках."
            else:
                message = f"Не удалось проверить API-токен. {outcome.error or 'Причина неизвестна.'}"
            wx.MessageBox(message, "Проверка API-токена GitFlic", wx.OK | wx.ICON_INFORMATION, self)

        run_async(work, done)

    def _saveToken(self) -> None:
        token = self._tokenValue()
        if token == self._savedToken:
            return
        if token:
            if not save_token(token):
                ui.message("Не удалось сохранить API-токен. Подробности записаны в журнал NVDA.")
                return
            ui.message("API-токен сохранён.")
        else:
            if not delete_token():
                ui.message("Не удалось удалить API-токен. Подробности записаны в журнал NVDA.")
                return
            ui.message("API-токен удалён.")
        self._savedToken = token

    def onSave(self):
        self._saveToken()
        try:
            set_pref("itemsPerPage", int(self.perPage.GetValue()))
        except (TypeError, ValueError):
            set_pref("itemsPerPage", items_per_page())
        set_pref("wrapFileText", bool(self.wrap.GetValue()))
