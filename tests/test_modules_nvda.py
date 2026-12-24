"""Tests des modules courts et du plugin principal, avec des stubs NVDA isolés."""

import builtins
import importlib.util
import logging
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


builtins._ = lambda text: text
ROOT = Path(__file__).resolve().parent.parent


class _Plugin:

    def __init__(self, *args, **kwargs):
        self.initArgs = (args, kwargs)

    def terminate(self):
        pass

    def getScript(self, gesture):
        return "script standard"


def _module(name, **attributes):
    module = types.ModuleType(name)
    module.__dict__.update(attributes)
    return module


def _load(path, **stubs):
    """Charge un module de l'extension sans modifier durablement sys.modules."""
    modules = {
        "addonHandler": _module("addonHandler", initTranslation=lambda: None, AddonError=Exception),
        "globalPluginHandler": _module("globalPluginHandler", GlobalPlugin=_Plugin),
        "appModuleHandler": _module("appModuleHandler", AppModule=_Plugin),
        "globalVars": _module("globalVars", appArgs=types.SimpleNamespace(secure=False)),
        "logHandler": _module("logHandler", log=logging.getLogger("tests")),
        "scriptHandler": _module(
            "scriptHandler", script=lambda **kwargs: (lambda function: function)
        ),
    }
    for name in ("api", "ui", "speech", "inputCore", "tones"):
        modules[name] = MagicMock()
    modules.update(stubs)
    file = ROOT / path
    options = {}
    name = "module_under_test"
    if file.name == "__init__.py":
        name = "package_under_test"
        options["submodule_search_locations"] = [str(file.parent)]
        for child in ("updater", "remoteRequests", "sharedMenu"):
            modules["%s.%s" % (name, child)] = MagicMock()
    spec = importlib.util.spec_from_file_location(name, file, **options)
    module = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {**modules, name: module}):
        spec.loader.exec_module(module)
    return module, modules


class OpenBookTests(unittest.TestCase):

    def setUp(self):
        self.speech = _module(
            "speech", mode="talk", cancelSpeech=lambda: None,
            SpeechMode=types.SimpleNamespace(off="off"),
        )
        self.speech.getState = lambda: types.SimpleNamespace(speechMode=self.speech.mode)
        self.speech.setSpeechMode = lambda mode: setattr(self.speech, "mode", mode)
        self.obu, _stubs = _load("appModules/obu.py", speech=self.speech)

    def test_constructor_accepts_nvda_arguments(self):
        module = self.obu.AppModule(1234, appName="obu")
        self.assertEqual(((1234,), {"appName": "obu"}), module.initArgs)

    def test_speech_mode_is_restored(self):
        for leave in ("event_appModule_loseFocus", "terminate"):
            with self.subTest(leave=leave):
                self.speech.mode = "beeps"
                module = self.obu.AppModule(1)
                module.event_appModule_gainFocus()
                module.event_appModule_gainFocus()
                self.assertEqual("off", self.speech.mode)
                getattr(module, leave)()
                self.assertEqual("beeps", self.speech.mode)


class NotepadTests(unittest.TestCase):

    def setUp(self):
        class NvdaNotepad(_Plugin):

            def event_UIA_elementSelected(self):
                return "onglet annoncé"

        native = _module("nvdaBuiltin.appModules.notepad", AppModule=NvdaNotepad)
        self.notepad, self.stubs = _load("appModules/notepad.py", **{
            "nvdaBuiltin": _module("nvdaBuiltin"),
            "nvdaBuiltin.appModules": _module("nvdaBuiltin.appModules", notepad=native),
            "nvdaBuiltin.appModules.notepad": native,
        })

    def test_nvda_notepad_features_are_kept(self):
        self.assertEqual("onglet annoncé", self.notepad.AppModule(1).event_UIA_elementSelected())

    def test_routing_gesture_is_recognised_among_all_identifiers(self):
        module = self.notepad.AppModule(1)
        gesture = types.SimpleNamespace(normalizedIdentifiers=(
            "br(baum.varioultra20):routing1", "br(baum.varioultra20):routing",
        ))
        self.assertEqual(module.script_brailleRouting, module.getScript(gesture))
        gesture.normalizedIdentifiers = ("kb:a",)
        self.assertEqual("script standard", module.getScript(gesture))

    def test_app_module_is_restored_after_error(self):
        focus = types.SimpleNamespace(appModule="origine")
        self.stubs["api"].getFocusObject.return_value = focus
        self.notepad.scriptHandler.findScript = MagicMock(side_effect=RuntimeError)
        with self.assertRaises(RuntimeError):
            self.notepad.handleGesture(MagicMock())
        self.assertEqual("origine", focus.appModule)


class BrailleTests(unittest.TestCase):

    def _switch(self, table):
        handler = MagicMock()
        handler.table = types.SimpleNamespace(fileName=table)
        tables = _module(
            "brailleTables", getTable=lambda name: types.SimpleNamespace(fileName=name)
        )
        module, stubs = _load(
            "globalPlugins/accesso_brl.py",
            braille=_module("braille", handler=handler), brailleTables=tables,
        )
        module.GlobalPlugin().script_switchBrailleGrade(None)
        return handler.table.fileName, stubs

    def test_active_table_is_really_changed(self):
        self.assertEqual("fr-bfu-g2.ctb", self._switch("fr-bfu-comp8.utb")[0])
        self.assertEqual("fr-bfu-comp8.utb", self._switch("fr-bfu-g2.ctb")[0])

    def test_unknown_table_is_left_unchanged(self):
        table, stubs = self._switch("en-ueb-g1.ctb")
        self.assertEqual("en-ueb-g1.ctb", table)
        stubs["ui"].message.assert_called_once()


class InstallerTests(unittest.TestCase):

    def _install(self, installed=False, secure=False, modal=False):
        """Exécute la commande ; renvoie le module, les stubs et les appels différés."""
        delayed = []
        module, stubs = _load(
            "globalPlugins/instAccesso.py",
            config=_module("config", isInstalledCopy=lambda: installed),
            wx=_module("wx", CallAfter=lambda function: delayed.append(function)),
        )
        stubs["globalVars"].appArgs.secure = secure
        module.showInstallGui = MagicMock()
        module.GlobalPlugin().script_installNVDA(None)
        module.showInstallGui.assert_not_called()
        message = _module("gui.message", isModalMessageBoxActive=lambda: modal)
        with patch.dict(sys.modules, {"gui": _module("gui"), "gui.message": message}):
            for function in delayed:
                function()
        return module, stubs, delayed

    def test_opens_outside_the_script_then_beeps(self):
        module, stubs, _delayed = self._install()
        module.showInstallGui.assert_called_once_with()
        stubs["tones"].beep.assert_called_once()

    def test_refused_when_installed_secure_or_modal(self):
        for options in ({"installed": True}, {"secure": True}, {"modal": True}):
            with self.subTest(**options):
                module, stubs, _delayed = self._install(**options)
                module.showInstallGui.assert_not_called()
                stubs["ui"].message.assert_called_once()


class MainPluginTests(unittest.TestCase):

    def setUp(self):
        gui = MagicMock()
        gui.settingsDialogs.SettingsPanel = object
        self.options = {"useFrenchNavGestures": True, "checkForUpdatesAtStartup": True}
        config = MagicMock()
        config.conf.__getitem__.return_value = self.options
        self.main, self.stubs = _load(
            "globalPlugins/AccessolutionsNvdaPro/__init__.py",
            gui=gui, wx=MagicMock(), config=config, core=MagicMock(), queueHandler=MagicMock(),
        )
        self.gestures = self.stubs["inputCore"].manager.localeGestureMap
        self.gestures.remove.side_effect = ValueError

    def test_gestures_follow_configuration_profiles(self):
        plugin = self.main.GlobalPlugin()
        self.assertEqual(1, self.gestures.load.call_count)
        plugin._on_config_profile_switch()
        self.assertEqual(1, self.gestures.load.call_count)
        self.options["useFrenchNavGestures"] = False
        plugin._on_config_profile_switch()
        self.assertFalse(self.main._navGesturesLoaded)
        self.options["useFrenchNavGestures"] = True
        plugin._on_config_profile_switch()
        self.assertEqual(2, self.gestures.load.call_count)

    def test_gestures_are_restored_after_configuration_reset(self):
        plugin = self.main.GlobalPlugin()
        queue = self.stubs["queueHandler"].queueFunction
        plugin._on_config_reset()
        self.assertEqual(1, self.gestures.load.call_count)
        restore = queue.call_args.args[1]
        restore()
        self.assertEqual(2, self.gestures.load.call_count)
        plugin.terminate()
        restore()
        self.assertEqual(2, self.gestures.load.call_count)

    def test_no_menu_nor_browser_in_secure_mode(self):
        self.stubs["globalVars"].appArgs.secure = True
        plugin = self.main.GlobalPlugin()
        self.main.sharedMenu.acquire.assert_not_called()
        with patch.object(self.main.webbrowser, "open") as browser:
            plugin._on_website_menu(None)
        browser.assert_not_called()

    def test_update_check_survives_missing_menu(self):
        self.main.sharedMenu.acquire.return_value = None
        plugin = self.main.GlobalPlugin()
        self.assertIsNone(plugin.update_item)
        plugin._start_update_check()
        plugin._handle_update_check_finished(None, None, False)


if __name__ == "__main__":
    unittest.main()
