# -*- coding: utf-8 -*-
# rechercheIncrementale.py 
# Version 2023.02.08

import ctypes
import unicodedata

import addonHandler
import globalPluginHandler
import speech
import api
import ui
import controlTypes
from logHandler import log
import inputCore
import queueHandler
import core
import textInfos
from scriptHandler import script

addonHandler.initTranslation()

try:
	REASON_CARET = controlTypes.OutputReason.CARET
except AttributeError:
	# NVDA < 2021.1
	REASON_CARET = controlTypes.REASON_CARET


SEARCH_TIMEOUT_MS = 4000

# Accents produits par les touches mortes et leur équivalent Unicode combinant.
_DEAD_KEY_ACCENTS = {
	"^": "\u0302",
	"¨": "\u0308",
	"`": "\u0300",
	"´": "\u0301",
	"~": "\u0303",
	"¸": "\u0327",
}
_VK_SHIFT, _VK_CONTROL, _VK_MENU, _VK_CAPITAL = 0x10, 0x11, 0x12, 0x14
_VK_WINDOWS = (0x5B, 0x5C)
_TO_UNICODE_NO_STATE_CHANGE = 0x04
_NUMPAD_OPERATORS = ("numpadplus", "numpadminus", "numpaddivide", "numpadmultiply")
_MISSING = object()


def _translateKey(gesture):
	"""Convertit la touche avec la disposition active.

	Renvoie (résultat, texte) ; un résultat négatif désigne une touche morte.
	"""
	vkCode = getattr(gesture, "vkCode", None)
	if vkCode is None:
		return 0, ""
	pressed = {vk for vk, _extended in getattr(gesture, "generalizedModifiers", None) or ()}
	if pressed.intersection(_VK_WINDOWS) or (_VK_MENU in pressed and _VK_CONTROL not in pressed):
		# Windows+touche et Alt+touche sont des commandes ; Ctrl+Alt équivaut à AltGr.
		return 0, ""
	user32 = ctypes.WinDLL("user32")
	user32.GetKeyboardLayout.restype = ctypes.c_void_p
	layout = user32.GetKeyboardLayout(api.getFocusObject().windowThreadID)
	states = (ctypes.c_ubyte * 256)()
	for modifier in (_VK_SHIFT, _VK_CONTROL, _VK_MENU):
		if modifier in pressed:
			states[modifier] = 0x80
	states[_VK_CAPITAL] = user32.GetKeyState(_VK_CAPITAL) & 1
	buffer = ctypes.create_unicode_buffer(8)
	result = user32.ToUnicodeEx(
		vkCode, getattr(gesture, "scanCode", None) or 0, states, buffer, len(buffer),
		_TO_UNICODE_NO_STATE_CHANGE, ctypes.c_void_p(layout),
	)
	return result, buffer.value[:abs(result)]


def _isDeadKey(gesture):
	"""Indique si la touche est une touche morte dans la disposition active."""
	return _translateKey(gesture)[0] < 0


def _applyDeadKey(accent, character):
	"""Combine une touche morte et le caractère suivant, comme le fait Windows."""
	if character == " ":
		return accent
	composed = unicodedata.normalize("NFC", character + _DEAD_KEY_ACCENTS[accent])
	return composed if len(composed) == 1 else accent + character


class GlobalPlugin(globalPluginHandler.GlobalPlugin):

	scriptCategory = _("Accessolutions")

	def __init__(self):
		super().__init__()
		self.searchString = ""
		self._searchCount = 0
		self._timeoutCount = 0
		self._searchActive = False
		self._treeInterceptor = None
		self._lastSearchedText = None
		self._lastSearchText = ""
		self._lastSearchTreeInterceptor = None
		self._nativeFindText = ""
		self._pendingDeadKey = ""

	@script(
		description=_("Lance une recherche incrémentale virtuelle dans un document web."),
		gesture="kb:control+i",
	)
	def script_rechercheIncrementale(self, gesture):
		focus = api.getFocusObject()
		treeInterceptor = getattr(focus, "treeInterceptor", None)
		if not self._isBrowsingWeb(treeInterceptor):
			# Hors document, ou en mode formulaire, Ctrl+I appartient à l'application (italique).
			gesture.send()
			return
		if not getattr(treeInterceptor, "isReady", True):
			ui.message(_("La recherche incrémentale est disponible uniquement dans un document web prêt."))
			return
		manager = inputCore.manager
		if manager is None:
			ui.message(_("La recherche incrémentale n'est pas disponible actuellement."))
			return
		currentCapture = getattr(manager, "_captureFunc", None)
		if currentCapture is not None and currentCapture != self._captureFunc:
			ui.message(_("Impossible de démarrer la recherche pendant une autre capture clavier."))
			return
		if self._searchActive:
			self._cancelSearch()
		webAccess = getattr(treeInterceptor, "webAccess", None)
		if webAccess is not None:
			webAccess.zone = None
		self.searchString = ""
		self._pendingDeadKey = ""
		self._lastSearchedText = None
		self._clearLastSearch()
		self._treeInterceptor = treeInterceptor
		self._searchActive = True
		# NVDA ne fournit pas d'API publique pour capturer temporairement les gestes.
		# L'accès privé est donc isolé et vérifié afin de ne jamais remplacer une
		# capture appartenant à NVDA ou à une autre extension.
		manager._captureFunc = self._captureFunc
		ui.message(_("Recherche incrémentale activée."))
		self._scheduleSearch()

	@script(
		description=_("Recherche l'occurrence suivante du dernier texte recherché."),
		gesture="kb:f3",
	)
	def script_findNext(self, gesture):
		if not self._isBrowsingWeb():
			gesture.send()
			return
		if self._findRelative(reverse=False):
			return
		self._delegateFind("script_findNext", gesture)

	@script(
		description=_("Recherche l'occurrence précédente du dernier texte recherché."),
		gesture="kb:shift+f3",
	)
	def script_findPrevious(self, gesture):
		if not self._isBrowsingWeb():
			gesture.send()
			return
		if self._findRelative(reverse=True):
			return
		self._delegateFind("script_findPrevious", gesture)

	def _detachCapture(self):
		manager = inputCore.manager
		if manager is not None and getattr(manager, "_captureFunc", None) == self._captureFunc:
			manager._captureFunc = None

	def _releaseCapture(self):
		self._detachCapture()
		self._searchActive = False
		self._pendingDeadKey = ""

	def _finishFromCapture(self, function, *args):
		"""Rend le clavier tout de suite et termine dans le fil principal de NVDA.

		La capture s'exécute dans le fil du crochet clavier de Windows : y chercher
		dans le document ou y parler retarderait toutes les frappes. La file conserve
		l'ordre, donc la recherche se termine avant le script de la touche transmise.
		"""
		self._detachCapture()
		queueHandler.queueFunction(
			queueHandler.eventQueue, function, *args, _immediate=True
		)

	def _finishAndFind(self, count, reverse, gesture):
		self.stopSearch(count)
		if not self._findRelative(reverse):
			self._delegateFind(
				"script_findPrevious" if reverse else "script_findNext", gesture
			)

	def _scheduleSearch(self):
		self._searchCount += 1
		count = self._searchCount
		# Le délai nul laisse NVDA terminer le traitement de la frappe avant de
		# déplacer le curseur virtuel et de parler la ligne trouvée.
		core.callLater(0, self._performSearch, count, self.searchString)
		self._scheduleTimeout()

	def _scheduleTimeout(self):
		"""Prolonge la saisie sans relancer ni invalider la recherche en cours."""
		self._timeoutCount += 1
		core.callLater(SEARCH_TIMEOUT_MS, self._onTimeout, self._timeoutCount)

	def _onTimeout(self, timeoutCount):
		if timeoutCount == self._timeoutCount:
			self.stopSearch(self._searchCount)

	def _isBrowsingWeb(self, treeInterceptor=None):
		"""Vrai dans un document web, hors mode formulaire."""
		if treeInterceptor is None:
			treeInterceptor = self._getCurrentTreeInterceptor()
		return self._isWebContext(treeInterceptor) and not getattr(
			treeInterceptor, "passThrough", False
		)

	def _getNativeFindText(self, treeInterceptor):
		"""Dernier texte cherché avec la commande Rechercher de NVDA (lecture seule)."""
		return getattr(treeInterceptor, "_lastFindText", "") or ""

	def _getCurrentTreeInterceptor(self):
		focus = api.getFocusObject()
		return getattr(focus, "treeInterceptor", None)

	def _isWebContext(self, treeInterceptor=None):
		if treeInterceptor is None:
			treeInterceptor = self._getCurrentTreeInterceptor()
		if treeInterceptor is None:
			return False
		try:
			if any(
				# Excel a aussi un BrowseModeTreeInterceptor, mais ce n'est pas un document.
				cls.__name__ == "BrowseModeDocumentTreeInterceptor"
				for cls in type(treeInterceptor).__mro__
			):
				return True
			return getattr(treeInterceptor, "webAccess", None) is not None
		except Exception:
			log.debug("Contexte web inaccessible", exc_info=True)
			return False

	def _isCurrentSearchDocument(self, treeInterceptor=None):
		target = self._treeInterceptor if treeInterceptor is None else treeInterceptor
		try:
			return self._getCurrentTreeInterceptor() is target
		except Exception:
			# L'objet Firefox peut être interrogé depuis le thread winInputHook.
			# En cas d'erreur COM, conserver la capture plutôt que de la laisser
			# remonter jusqu'à inputCore, qui la désactiverait définitivement.
			log.debug("Contexte de recherche momentanément inaccessible", exc_info=True)
			return True

	def _clearLastSearch(self):
		self._lastSearchText = ""
		self._lastSearchTreeInterceptor = None

	def _delegateFind(self, scriptName, gesture):
		treeInterceptor = self._getCurrentTreeInterceptor()
		findScript = getattr(treeInterceptor, scriptName, None)
		if findScript is not None:
			findScript(gesture)

	def _getGestureIdentifier(self, gesture):
		identifiers = [
			identifier
			for identifier in (getattr(gesture, "normalizedIdentifiers", None) or ())
			if isinstance(identifier, str) and identifier.startswith("kb")
		]
		return min(identifiers, key=len) if identifiers else None

	def _getGestureMain(self, gesture, gestureIdentifier):
		if gestureIdentifier:
			prefix, separator, main = gestureIdentifier.partition(":")
			if separator and prefix:
				return main
		main = getattr(gesture, "mainKeyName", "") or ""
		return main.casefold() if isinstance(main, str) else ""

	def _getCharacter(self, gesture):
		# KeyboardInputGesture.character utilise la conversion officielle de NVDA.
		# Elle tient compte du thread de la fenêtre focalisée, de la disposition
		# active, des modificateurs, des touches mortes et d'AltGr. Une conversion
		# locale avec ToUnicodeEx risquerait notamment de transformer 1 en & sur
		# un clavier français.
		character = getattr(gesture, "character", _MISSING)
		if character is _MISSING:
			# NVDA 2026.1 ne fournit pas encore cette propriété.
			return _translateKey(gesture)[1]
		return character or ""

	def _isCommand(self, keys):
		"""Reconnaît les commandes NVDA dont la touche produit aussi un caractère."""
		if "nvda" in keys:
			return True
		# Sans verrouillage numérique, ces touches sont des commandes de NVDA.
		return "numlock" not in keys and not keys.isdisjoint(_NUMPAD_OPERATORS)

	def _getFallbackCharacter(self, gesture, main):
		try:
			if not getattr(gesture, "isCharacter", False):
				return ""
			keyName = getattr(gesture, "mainKeyName", "") or ""
		except Exception:
			log.debug("Caractère de repli inaccessible", exc_info=True)
			return ""
		if keyName == "space" or main == "space":
			return " "
		if isinstance(keyName, str) and len(keyName) == 1:
			return keyName
		return main if isinstance(main, str) and len(main) == 1 else ""

	def _findFromStart(self, treeInterceptor, searchText):
		info = treeInterceptor.makeTextInfo(textInfos.POSITION_FIRST)
		try:
			# TextInfo.find() ignore volontairement la position courante. Pour ne
			# pas ignorer une occurrence située au tout début du document, traiter
			# explicitement le premier paragraphe.
			firstParagraph = info.copy()
			firstParagraph.expand(textInfos.UNIT_PARAGRAPH)
			if (firstParagraph.text or "").casefold().startswith(searchText.casefold()):
				start = firstParagraph.moveToCodepointOffset(0)
				return start, True
		except (AttributeError, LookupError, NotImplementedError, RuntimeError, ValueError):
			# Certains documents ne prennent pas en charge toutes les opérations
			# de positionnement par point de code. La recherche native reste alors
			# le meilleur mécanisme de repli.
			pass
		return info, info.find(searchText, caseSensitive=False)

	def _announceSearchResult(self, treeInterceptor, info):
		lineInfo = info.copy()
		lineInfo.expand(textInfos.UNIT_LINE)
		treeInterceptor.selection = info
		speech.speakTextInfo(
			lineInfo,
			unit=textInfos.UNIT_LINE,
			reason=REASON_CARET,
		)

		# Lire aussi la suite du paragraphe sans répéter la ligne déjà annoncée.
		try:
			paragraphInfo = info.copy()
			paragraphInfo.expand(textInfos.UNIT_PARAGRAPH)
			paragraphRemainder = paragraphInfo.copy()
			paragraphRemainder.setEndPoint(lineInfo, "startToEnd")
			if (paragraphRemainder.text or "").strip():
				speech.speakTextInfo(
					paragraphRemainder,
					unit=textInfos.UNIT_PARAGRAPH,
					reason=REASON_CARET,
				)
		except Exception:
			log.debugWarning("Lecture du reste du paragraphe impossible", exc_info=True)

	def _findRelative(self, reverse):
		treeInterceptor = self._lastSearchTreeInterceptor
		searchText = self._lastSearchText
		if treeInterceptor is None or not searchText:
			return False
		if not self._isCurrentSearchDocument(treeInterceptor):
			self._clearLastSearch()
			return False
		if self._getNativeFindText(treeInterceptor) is not self._nativeFindText:
			# L'utilisateur a fait depuis une recherche Ctrl+F : elle est prioritaire.
			# Chaque validation du dialogue crée une nouvelle chaîne : comparer
			# l'identité détecte aussi une recherche refaite avec le même texte.
			self._clearLastSearch()
			return False

		try:
			try:
				info = treeInterceptor.makeTextInfo(textInfos.POSITION_SELECTION)
			except (AttributeError, LookupError, NotImplementedError, RuntimeError):
				info = treeInterceptor.makeTextInfo(textInfos.POSITION_CARET)
			# OffsetsTextInfo.find() ignore la position courante. Replier au
			# début pour avancer et à la fin pour reculer évite de sauter une
			# occurrence adjacente selon le sens de recherche demandé.
			info.collapse(end=reverse)
			found = info.find(searchText, caseSensitive=False, reverse=reverse)
			speech.cancelSpeech()
			if not found:
				ui.message(_("%s introuvable") % searchText)
				return True
			self._announceSearchResult(treeInterceptor, info)
			return True
		except Exception:
			ui.message(_("Une erreur est survenue pendant la recherche."))
			log.exception("Recherche relative impossible")
			return True

	def _captureFunc(self, gesture):
		try:
			return self._captureGesture(gesture)
		except Exception:
			# inputCore désactive sa capture lorsqu'elle lève une exception.
			# Une erreur COM transitoire ne doit donc pas fermer la recherche.
			log.exception("Capture de la recherche incrémentale impossible")
			return True

	def _captureGesture(self, gesture):
		if not self._searchActive:
			return True
		if not self._isCurrentSearchDocument():
			# Le document a changé : ne jamais appliquer la requête à un autre document.
			self._releaseCapture()
			self._treeInterceptor = None
			self._clearLastSearch()
			return True
		if gesture.isModifier:
			return True

		gestureIdentifier = self._getGestureIdentifier(gesture)
		main = self._getGestureMain(gesture, gestureIdentifier)
		keys = set(main.split("+"))
		if self._isCommand(keys):
			self._finishFromCapture(self.stopSearch, self._searchCount)
			return True

		# Un clavier NVDA fournit normalement un identifiant kb, mais certains
		# gestes clavier peuvent ne pas en fournir. Le caractère reste la source
		# fiable pour continuer la saisie dans la recherche incrémentale.
		characterRead = True
		try:
			character = self._getCharacter(gesture)
		except Exception:
			log.exception("getCharacter")
			character = ""
			characterRead = False
		if isinstance(character, str) and character and all(char.isprintable() for char in character):
			if self._pendingDeadKey:
				character = _applyDeadKey(self._pendingDeadKey, character)
				self._pendingDeadKey = ""
			elif self._startsAccent(gesture, character):
				self._pendingDeadKey = character
				self._scheduleTimeout()
				return False
			self.searchString += character
			self._scheduleSearch()
			return False

		if main in ("escape", "esc"):
			self._finishFromCapture(self._cancelSearch)
			return False
		if main in ("enter", "numpadenter"):
			self._finishFromCapture(self.stopSearch, self._searchCount)
			return False
		if keys in ({"tab"}, {"shift", "tab"}):
			self._finishFromCapture(self.stopSearch, self._searchCount)
			return True
		# NVDA normalise Maj+F3 en « f3+shift » : ne pas dépendre de l'ordre.
		if keys in ({"f3"}, {"shift", "f3"}):
			if not self.searchString:
				self._releaseCapture()
				self._treeInterceptor = None
				return True
			reverse = "shift" in keys
			self._finishFromCapture(
				self._finishAndFind, self._searchCount, reverse, gesture
			)
			return False
		if main == "backspace":
			if self._pendingDeadKey:
				self._pendingDeadKey = ""
				self._scheduleTimeout()
				return False
			self.searchString = self.searchString[:-1]
			self._scheduleSearch()
			return False

		fallbackCharacter = self._getFallbackCharacter(gesture, main)
		if fallbackCharacter and all(char.isprintable() for char in fallbackCharacter):
			self.searchString += fallbackCharacter
			self._scheduleSearch()
			return False

		if characterRead is False:
			try:
				if getattr(gesture, "isCharacter", False):
					# Garder la capture active même si le caractère ne peut pas être
					# récupéré pendant une erreur COM transitoire.
					return False
			except Exception:
				log.debug("Type de geste inaccessible", exc_info=True)

		if not main:
			self._releaseCapture()
			self._treeInterceptor = None
			self._clearLastSearch()
			return True

		# Une commande non textuelle met fin à la capture sans bloquer NVDA.
		self._finishFromCapture(self.stopSearch, self._searchCount)
		return True

	def _startsAccent(self, gesture, character):
		if character not in _DEAD_KEY_ACCENTS:
			return False
		try:
			return _isDeadKey(gesture)
		except Exception:
			log.debug("Touche morte indéterminée", exc_info=True)
			return False

	def _performSearch(self, count, searchText):
		if (
			count != self._searchCount
			or not self._searchActive
			or searchText != self.searchString
		):
			return
		if not searchText:
			self._lastSearchedText = ""
			self._clearLastSearch()
			return
		if not self._isCurrentSearchDocument():
			self._releaseCapture()
			self._treeInterceptor = None
			self._clearLastSearch()
			return

		treeInterceptor = self._treeInterceptor
		try:
			info, found = self._findFromStart(treeInterceptor, searchText)
			self._lastSearchedText = searchText
			speech.cancelSpeech()
			if not found:
				self._clearLastSearch()
				ui.message(_("%s introuvable") % searchText)
				return

			# La sélection et la lecture restent virtuelles : aucune fenêtre n'est
			# créée et aucune touche n'est envoyée à la page web.
			self._lastSearchText = searchText
			self._lastSearchTreeInterceptor = treeInterceptor
			self._nativeFindText = self._getNativeFindText(treeInterceptor)
			self._announceSearchResult(treeInterceptor, info)
		except Exception:
			ui.message(_("Une erreur est survenue pendant la recherche."))
			log.exception("Recherche incrémentale impossible")

	def stopSearch(self, count):
		if count != self._searchCount or not self._searchActive:
			return

		if self.searchString and self._lastSearchedText != self.searchString:
			self._performSearch(count, self.searchString)
			if not self._searchActive:
				return

		searchText = self.searchString
		self._releaseCapture()
		self._treeInterceptor = None
		self._searchCount += 1
		if not searchText:
			self._clearLastSearch()
			speech.cancelSpeech()
			speech.speakMessage(_("Recherche annulée."))

	def _cancelSearch(self):
		if not self._searchActive:
			return
		self._searchCount += 1
		self._releaseCapture()
		self._treeInterceptor = None
		self.searchString = ""
		self._lastSearchedText = None
		self._clearLastSearch()
		speech.cancelSpeech()
		speech.speakMessage(_("Recherche annulée."))

	def terminate(self):
		self._searchCount += 1
		self._releaseCapture()
		self._treeInterceptor = None
		self._clearLastSearch()
		super().terminate()

