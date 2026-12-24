# -*- coding: utf-8 -*-
# accesso_brl
# Version 2018.06.19
# Copyright Accessolutions
#A part of NonVisual Desktop Access (NVDA)
#This file is covered by the GNU General Public License.
#See the file COPYING for more details.

import globalPluginHandler
import braille
import brailleTables
import ui
import api
import speech
import addonHandler

addonHandler.initTranslation()

class GlobalPlugin(globalPluginHandler.GlobalPlugin):

	def script_switchBrailleGrade(self, gesture):
		handler = braille.handler
		# Lire la table active et non la configuration, qui peut valoir « auto ».
		table = handler.table.fileName if handler is not None else None
		if table == "fr-bfu-comp8.utb":
			newTable, message = "fr-bfu-g2.ctb", _("Braille abrégé")
		elif table == "fr-bfu-g2.ctb":
			newTable, message = "fr-bfu-comp8.utb", _("Braille intégral")
		else:
			ui.message(_("Table braille inconnue"))
			return
		# Affecter handler.table change la table active et enregistre le choix.
		handler.table = brailleTables.getTable(newTable)
		speech.speakMessage(message)
		focus = api.getFocusObject()
		if focus is not None:
			handler.handleUpdate(focus)

	script_switchBrailleGrade.__doc__ = _("Bascule entre braille intégral et braille abrégé")
	script_switchBrailleGrade.category = _("Braille")
	
	__gestures = {
		"kb:windows+control+b" : "switchBrailleGrade",
	}
