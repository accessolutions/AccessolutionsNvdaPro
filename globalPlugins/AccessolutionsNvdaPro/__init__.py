# -*- coding: utf-8 -*-

import globalPluginHandler
import os
import ui
import webbrowser
from logHandler import log
import inputCore
import config
import core
import wx
import gui
import globalVars
import queueHandler
from . import remoteRequests
from . import updater
from . import sharedMenu
import addonHandler
from scriptHandler import script
addonHandler.initTranslation()

ACCESSOLUTIONS_WEBSITE = "https://accessolutions.fr"

confSpecs = {
	"useFrenchNavGestures": "boolean(default=true)",
	"checkForUpdatesAtStartup": "boolean(default=true)",
}
config.conf.spec["AccessolutionsNVDAPro"] = confSpecs


# Associations ajoutées par gestures.ini. Elles sont retirées avant chaque
# chargement afin d'éviter les doublons dans la carte globale de NVDA.
_NAV_GESTURE_MAPPINGS = (
	("cursorManager", "CursorManager", "find", "kb:control+f"),
	("browseMode", "BrowseModeTreeInterceptor", "refreshBuffer", "kb:nvda+escape"),
	("browseMode", "BrowseModeTreeInterceptor", "moveToStartOfContainer", "kb:q+shift"),
	("browseMode", "BrowseModeTreeInterceptor", "previousTable", "kb:y+shift"),
	("browseMode", "BrowseModeTreeInterceptor", "previousHeading", "kb:shift+t"),
	("browseMode", "BrowseModeTreeInterceptor", "previousButton", "kb:shift+u"),
	("browseMode", "BrowseModeTreeInterceptor", "previousComboBox", "kb:shift+z"),
	("browseMode", "BrowseModeTreeInterceptor", "previousNotLinkBlock", "kb:shift+b"),
	("browseMode", "BrowseModeTreeInterceptor", "previousBlockQuote", "kb:shift+c"),
	("browseMode", "BrowseModeTreeInterceptor", "previousFrame", "kb:shift+h"),
	("browseMode", "BrowseModeTreeInterceptor", "previousUnvisitedLink", "kb:shift+n"),
	("browseMode", "BrowseModeTreeInterceptor", "nextTable", "kb:y"),
	("browseMode", "BrowseModeTreeInterceptor", "nextComboBox", "kb:z"),
	("browseMode", "BrowseModeTreeInterceptor", "nextButton", "kb:u"),
	("browseMode", "BrowseModeTreeInterceptor", "nextHeading", "kb:t"),
	("browseMode", "BrowseModeTreeInterceptor", "movePastEndOfContainer", "kb:q"),
	("browseMode", "BrowseModeTreeInterceptor", "nextUnvisitedLink", "kb:n"),
	("browseMode", "BrowseModeTreeInterceptor", "nextFrame", "kb:h"),
	("browseMode", "BrowseModeTreeInterceptor", "nextBlockQuote", "kb:c"),
	("browseMode", "BrowseModeTreeInterceptor", "nextNotLinkBlock", "kb:b"),
)


_navGesturesLoaded = False


def _navGesturesPath():
	return os.path.abspath(os.path.join(
		os.path.dirname(__file__), "gestures.ini"
	))


def unloadNavGestures():
	"""Retire toutes les associations de navigation de cette extension."""
	global _navGesturesLoaded
	_navGesturesLoaded = False
	gestureMap = inputCore.manager.localeGestureMap
	for moduleName, className, scriptName, gesture in _NAV_GESTURE_MAPPINGS:
		while True:
			try:
				gestureMap.remove(gesture, moduleName, className, scriptName)
			except ValueError:
				break


def loadNavGestures():
	global _navGesturesLoaded
	unloadNavGestures()
	inputCore.manager.localeGestureMap.load(_navGesturesPath())
	_navGesturesLoaded = True


def syncNavGestures(force=False):
	"""Aligne les raccourcis sur l'option du profil de configuration actif."""
	enabled = config.conf["AccessolutionsNVDAPro"]["useFrenchNavGestures"]
	if enabled == _navGesturesLoaded and not force:
		return
	if enabled:
		loadNavGestures()
	else:
		unloadNavGestures()


class SettingsDlg(gui.settingsDialogs.SettingsPanel):

	title = _("AccessolutionsNVDAPro")

	def makeSettings(self, settingsSizer):
		self._saveCompleted = False
		self.newVal = None
		sHelper = gui.guiHelper.BoxSizerHelper(self, sizer=settingsSizer)
		self.useFrenchNavGestures = sHelper.addItem(wx.CheckBox(
			self,
			label=_("En mode navigation, utiliser des raccourcis similaires à JAWS"))
		)
		self.useFrenchNavGestures.SetValue(
			config.conf["AccessolutionsNVDAPro"]["useFrenchNavGestures"]
		)
		self.checkForUpdatesAtStartup = sHelper.addItem(wx.CheckBox(
			self,
			label=_("Rechercher automatiquement les mises à jour au démarrage de NVDA")
		))
		self.checkForUpdatesAtStartup.SetValue(
			config.conf["AccessolutionsNVDAPro"]["checkForUpdatesAtStartup"]
		)

	def onSave(self):
		self._saveCompleted = False
		self.oldVal = config.conf["AccessolutionsNVDAPro"]["useFrenchNavGestures"]
		self.newVal = self.useFrenchNavGestures.GetValue()
		config.conf["AccessolutionsNVDAPro"]["useFrenchNavGestures"] = self.newVal
		config.conf["AccessolutionsNVDAPro"]["checkForUpdatesAtStartup"] = self.checkForUpdatesAtStartup.GetValue()
		if self.newVal == self.oldVal:
			self._saveCompleted = True
			return
		self._saveCompleted = True

	def postSave(self):
		if not getattr(self, "_saveCompleted", False):
			return
		self._saveCompleted = False
		syncNavGestures(force=True)


class GlobalPlugin(globalPluginHandler.GlobalPlugin):

	scriptCategory = _("Accessolutions")

	def __init__(self):
		super(GlobalPlugin, self).__init__()
		self.update_manager = updater.UpdateManager()
		self._startup_update_checked = False
		self._terminated = False
		self._startup_update_registered = False
		self._startup_fallback_timer = None
		self._startup_update_timer = None
		self._menu_state = None
		self._menu_owner = "accessolutionsNVDAPro"
		self.remote_item = None
		self.website_item = None
		self.update_item = None
		self.submenu_item = None
		self._remote_menu_handler = None
		self._website_menu_handler = None
		self._update_menu_handler = None
		self.createMenu()
		gui.settingsDialogs.NVDASettingsDialog.categoryClasses.append(
			SettingsDlg
		)
		syncNavGestures(force=True)
		config.post_configProfileSwitch.register(self._on_config_profile_switch)
		config.post_configReset.register(self._on_config_reset)
		try:
			core.postNvdaStartup.register(self.postStartupHandler)
			self._startup_update_registered = True
		except AttributeError:
			# Fallback for NVDA versions without the post-startup extension point.
			self._startup_fallback_timer = wx.CallLater(10000, self.postStartupHandler)

	def _on_config_profile_switch(self):
		if not self._terminated:
			syncNavGestures()

	def _on_config_reset(self):
		# NVDA recharge sa carte de gestes juste après cette notification, ce qui
		# efface les nôtres : attendre la fin de la réinitialisation.
		queueHandler.queueFunction(queueHandler.eventQueue, self._restore_nav_gestures)

	def _restore_nav_gestures(self):
		if not self._terminated:
			syncNavGestures(force=True)

	def createMenu(self):
		if getattr(globalVars.appArgs, "secure", False):
			# Sur les écrans sécurisés, NVDA a les droits du système : ne proposer
			# ni navigateur, ni connexion distante, ni mise à jour.
			return
		tray = getattr(getattr(gui, "mainFrame", None), "sysTrayIcon", None)
		system_menu = getattr(tray, "menu", None)
		self._menu_state = sharedMenu.acquire(
			system_menu,
			self._menu_owner,
			event_source=tray,
			title=_("&Accessolutions"),
			position=2,
		)
		if self._menu_state is None:
			return
		self.accessolutionsMenu = self._menu_state.menu
		self.remote_item = sharedMenu.addItem(
			self._menu_state,
			self._menu_owner,
			_("&Assistance à distance"),
			_("Effectue une demande d'assistance pour une prise de contrôle de l'ordinateur à distance par un technicien Accessolutions"),
			self._on_remote_menu,
		)
		self.website_item = sharedMenu.addItem(
			self._menu_state,
			self._menu_owner,
			_("Produits et services pour personnes déficientes visuelles - Accessolutions"),
			_("Ouvre le site Accessolutions dans le navigateur par défaut"),
			self._on_website_menu,
			key=sharedMenu.WEBSITE_ITEM_KEY,
		)
		self.update_item = sharedMenu.addItem(
			self._menu_state,
			self._menu_owner,
			_("Vérifier les mises à jour..."),
			_("Rechercher une nouvelle version d'Accessolutions NVDA Pro"),
			self._on_update_menu,
		)

	def _on_remote_menu(self, event):
		if not self._terminated:
			remoteRequests.runRemote()

	def _on_update_menu(self, event):
		if not self._terminated:
			self._start_update_check(manual=True)

	def _on_website_menu(self, event):
		if self._terminated or getattr(globalVars.appArgs, "secure", False):
			return
		try:
			if not webbrowser.open(ACCESSOLUTIONS_WEBSITE, new=2):
				raise webbrowser.Error("Le navigateur par défaut n'a pas été lancé")
		except (OSError, webbrowser.Error):
			log.exception("Impossible d'ouvrir le site Accessolutions")
			ui.message(_("Impossible d'ouvrir le site Accessolutions dans le navigateur par défaut."))

	def removeMenu(self):
		self._stop_timer("_startup_fallback_timer")
		self._stop_timer("_startup_update_timer")
		if self._startup_update_registered:
			try:
				core.postNvdaStartup.unregister(self.postStartupHandler)
			except (AttributeError, ValueError):
				pass
			self._startup_update_registered = False
		try:
			gui.settingsDialogs.NVDASettingsDialog.categoryClasses.remove(SettingsDlg)
		except ValueError:
			pass
		sharedMenu.release(self._menu_state, self._menu_owner)
		self._menu_state = None
		self.remote_item = None
		self.website_item = None
		self.update_item = None
		self._remote_menu_handler = None
		self._website_menu_handler = None
		self._update_menu_handler = None

	def _stop_timer(self, attribute):
		timer = getattr(self, attribute, None)
		if timer is None:
			return
		try:
			timer.Stop()
		except (AttributeError, RuntimeError):
			pass
		setattr(self, attribute, None)

	def terminate(self):
		if self._terminated:
			return
		self._terminated = True
		config.post_configProfileSwitch.unregister(self._on_config_profile_switch)
		config.post_configReset.unregister(self._on_config_reset)
		self._stop_timer("_startup_fallback_timer")
		self._stop_timer("_startup_update_timer")
		self.update_manager.terminate()
		self.removeMenu()
		unloadNavGestures()
		super(GlobalPlugin, self).terminate()

	def postStartupHandler(self):
		self._startup_fallback_timer = None
		if self._terminated or self._startup_update_checked:
			return
		self._startup_update_checked = True
		if getattr(globalVars.appArgs, "secure", False):
			return
		if not config.conf["AccessolutionsNVDAPro"]["checkForUpdatesAtStartup"]:
			return
		# Let NVDA finish loading its add-ons and its GUI before starting network I/O.
		self._startup_update_timer = wx.CallLater(
			5000, self._run_startup_update_check
		)

	def _run_startup_update_check(self):
		self._startup_update_timer = None
		self._start_update_check(manual=False)

	def _current_addon_version(self):
		try:
			return str(addonHandler.getCodeAddon().manifest["version"])
		except (addonHandler.AddonError, AttributeError, KeyError):
			return "0.0.0"

	def _enable_update_item(self, enabled):
		# L'entrée n'existe pas si le menu de NVDA était indisponible.
		if self.update_item is not None:
			self.update_item.Enable(enabled)

	def _start_update_check(self, manual=False):
		if self._terminated:
			return
		started = self.update_manager.check_async(
			current_version=self._current_addon_version(),
			callback=self._on_update_check_finished,
			manual=manual,
		)
		if started:
			self._enable_update_item(False)
		elif manual:
			gui.messageBox(
				_("Une vérification des mises à jour est déjà en cours."),
				_("Mise à jour d'Accessolutions NVDA Pro"),
				wx.OK | wx.ICON_INFORMATION,
			)

	def _on_update_check_finished(self, update, error, manual):
		wx.CallAfter(self._handle_update_check_finished, update, error, manual)

	def _handle_update_check_finished(self, update, error, manual):
		if self._terminated:
			return
		self._enable_update_item(True)
		if error:
			if manual:
				gui.messageBox(
					_("Impossible de rechercher les mises à jour.\n\n{error}").format(error=error),
					_("Mise à jour d'Accessolutions NVDA Pro"),
					wx.OK | wx.ICON_ERROR,
				)
			return
		if update is None:
			if manual:
				gui.messageBox(
					_("Accessolutions NVDA Pro est à jour."),
					_("Mise à jour d'Accessolutions NVDA Pro"),
					wx.OK | wx.ICON_INFORMATION,
				)
			return
		message = _(
			"Une mise à jour d'Accessolutions NVDA Pro est disponible : version {version}.\n\n"
			"Voulez-vous la télécharger et l'installer maintenant ?"
		).format(version=update.version)
		if gui.messageBox(
			message,
			_("Mise à jour d'Accessolutions NVDA Pro"),
			wx.YES | wx.NO | wx.ICON_INFORMATION,
		) != wx.YES:
			return
		self._enable_update_item(False)
		if not self.update_manager.download_async(
			update,
			lambda path, error: self._on_update_download_finished(update, path, error),
		):
			self._enable_update_item(True)
			gui.messageBox(
				_("Une autre opération de mise à jour est déjà en cours."),
				_("Mise à jour d'Accessolutions NVDA Pro"),
				wx.OK | wx.ICON_INFORMATION,
			)

	def _on_update_download_finished(self, update, path, error):
		wx.CallAfter(self._handle_update_download_finished, update, path, error)

	def _handle_update_download_finished(self, update, path, error):
		if self._terminated:
			if path:
				updater.remove_temporary_file(path)
			return
		self._enable_update_item(True)
		if error:
			gui.messageBox(
				_("Impossible de télécharger ou de vérifier la mise à jour.\n\n{error}").format(error=error),
				_("Mise à jour d'Accessolutions NVDA Pro"),
				wx.OK | wx.ICON_ERROR,
			)
			return
		try:
			updater.install_package(path, expected_version=update.version)
		except Exception as error:
			gui.messageBox(
				_("NVDA n'a pas pu installer la mise à jour.\n\n{error}").format(error=error),
				_("Mise à jour d'Accessolutions NVDA Pro"),
				wx.OK | wx.ICON_ERROR,
			)
		else:
			if gui.messageBox(
				_("La mise à jour est installée. NVDA doit être redémarré pour terminer l'installation. Redémarrer maintenant ?"),
				_("Mise à jour d'Accessolutions NVDA Pro"),
				wx.YES | wx.NO | wx.ICON_INFORMATION,
			) == wx.YES:
				core.restart()
		finally:
			if path:
				updater.remove_temporary_file(path)

	@script(
		description=_("Demande une assistance à distance Accessolutions"),
		gesture="kb:windows+control+r",
	)
	def script_runRemote(self, gesture):
		wx.CallAfter(remoteRequests.runRemote)
