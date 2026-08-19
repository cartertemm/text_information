# settings.py
# Configuration and settings panel for the text information add-on.
# Copyright (C) 2018 Carter Temm

import wx

import config
from gui import guiHelper
from gui.settingsDialogs import SettingsPanel

import providers

CONFIG_SECTION = "textInformation"
CONFIG_SPEC = {
	"definitionSource": 'option({0}, default="{1}")'.format(
		", ".join('"{0}"'.format(p.name) for p in providers.PROVIDERS),
		providers.DEFAULT_PROVIDER.name,
	),
	"useFallback": "boolean(default=False)",
}


def initialize():
	config.conf.spec[CONFIG_SECTION] = CONFIG_SPEC


def get_definition_provider():
	return providers.get_provider(config.conf[CONFIG_SECTION]["definitionSource"])


def should_use_fallback():
	return config.conf[CONFIG_SECTION]["useFallback"]


class TextInformationSettingsPanel(SettingsPanel):
	# translators: title of the add-on's settings category in NVDA's settings dialog
	title = _("Text Information")

	def makeSettings(self, settingsSizer):
		helper = guiHelper.BoxSizerHelper(self, sizer=settingsSizer)
		# Provider names are proper nouns, so they are deliberately not translated
		self.sourceChoice = helper.addLabeledControl(
			# translators: label for the dictionary used to look up word definitions
			_("Dictionary for word &definitions:"),
			wx.Choice,
			choices=[p.displayName for p in providers.PROVIDERS],
		)
		names = [p.name for p in providers.PROVIDERS]
		current = config.conf[CONFIG_SECTION]["definitionSource"]
		self.sourceChoice.SetSelection(names.index(current) if current in names else 0)
		self.fallbackCheckBox = helper.addItem(
			# translators: label for the option to look elsewhere when the chosen dictionary
			# has no definition, or no pronunciation audio, for a word
			wx.CheckBox(
				self,
				label=_("If the selected dictionary lacks a definition or &pronunciation, try another source"),
			)
		)
		self.fallbackCheckBox.SetValue(config.conf[CONFIG_SECTION]["useFallback"])

	def onSave(self):
		selection = self.sourceChoice.GetSelection()
		if selection != wx.NOT_FOUND:
			config.conf[CONFIG_SECTION]["definitionSource"] = providers.PROVIDERS[selection].name
		config.conf[CONFIG_SECTION]["useFallback"] = self.fallbackCheckBox.GetValue()
