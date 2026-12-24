# -*- coding: utf-8 -*-
"""Tests indépendants des contrôles de mise à jour.

NVDA n’est pas disponible dans l’environnement CI. Les modules NVDA importés
par updater sont donc remplacés par de petits stubs avant le chargement ciblé
du module.
"""

import builtins
import hashlib
import importlib.util
import io
import json
import os
import sys
import threading
import time
import types
import unittest
from unittest.mock import patch
import zipfile


builtins._ = lambda text: text

addon_handler = types.ModuleType("addonHandler")
addon_handler.AddonError = type("AddonError", (Exception,), {})
addon_handler.initTranslation = lambda: None
sys.modules["addonHandler"] = addon_handler

global_vars = types.ModuleType("globalVars")
global_vars.appArgs = types.SimpleNamespace(secure=False)
sys.modules["globalVars"] = global_vars


_UPDATER_PATH = os.path.join(
    os.path.dirname(os.path.dirname(__file__)),
    "globalPlugins",
    "AccessolutionsNvdaPro",
    "updater.py",
)
_spec = importlib.util.spec_from_file_location("updater_under_test", _UPDATER_PATH)
updater = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(updater)


class UpdaterTests(unittest.TestCase):

    @staticmethod
    def _package(version="2026.08.26.0001", name="AccessolutionsNVDAPro"):
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as package:
            package.writestr(
                "manifest.ini",
                "name = %s\nversion = %s\n" % (name, version),
            )
            package.writestr("globalPlugins/example.py", "# test\n")
        return output.getvalue()

    def test_sha256_parser_rejects_ambiguous_content(self):
        first = "a" * 64
        second = "b" * 64
        self.assertIsNone(updater._parse_sha256(first + "\n" + second))

    def test_sha256_parser_matches_requested_asset(self):
        first = "a" * 64
        second = "b" * 64
        content = "%s  other.nvda-addon\n%s  AccessolutionsNVDAPro-1.nvda-addon\n" % (
            first,
            second,
        )
        self.assertEqual(
            second,
            updater._parse_sha256(
                content,
                expected_filename="AccessolutionsNVDAPro-1.nvda-addon",
            ),
        )

    def test_package_version_must_match(self):
        package = self._package()
        updater._validate_package(package, "2026.08.26.0001")
        with self.assertRaises(updater.UpdateError):
            updater._validate_package(package, "2026.08.27.0001")

    def test_download_validates_package_before_writing(self):
        package = self._package()
        update = types.SimpleNamespace(
            asset_url="https://github.com/Accessolutions/AccessolutionsNVDAPro/releases/download/test/package.nvda-addon",
            sha256=hashlib.sha256(package).hexdigest(),
            version="2026.08.26.0001",
        )
        old_fetch = updater._fetch_bytes
        old_can_write = updater._can_write_to_disk
        updater._fetch_bytes = lambda url, cancellation=None: package
        updater._can_write_to_disk = lambda: True
        try:
            path = updater.download_update(update)
            try:
                self.assertTrue(os.path.isfile(path))
            finally:
                updater.remove_temporary_file(path)
        finally:
            updater._fetch_bytes = old_fetch
            updater._can_write_to_disk = old_can_write

    def test_download_rejects_package_with_wrong_version(self):
        package = self._package(version="2026.08.26.0002")
        update = types.SimpleNamespace(
            asset_url="https://github.com/Accessolutions/AccessolutionsNVDAPro/releases/download/test/package.nvda-addon",
            sha256=hashlib.sha256(package).hexdigest(),
            version="2026.08.26.0001",
        )
        old_fetch = updater._fetch_bytes
        old_can_write = updater._can_write_to_disk
        updater._fetch_bytes = lambda url, cancellation=None: package
        updater._can_write_to_disk = lambda: True
        try:
            with self.assertRaises(updater.UpdateError):
                updater.download_update(update)
        finally:
            updater._fetch_bytes = old_fetch
            updater._can_write_to_disk = old_can_write


class CheckForUpdateTests(unittest.TestCase):

    @staticmethod
    def _release(version, body):
        name = "AccessolutionsNVDAPro-%s.nvda-addon" % version
        return {
            "tag_name": "v" + version,
            "body": body,
            "assets": [{"name": name, "browser_download_url": "https://github.com/x/" + name}],
        }

    def _check(self, data):
        with patch.object(updater, "_fetch_bytes", return_value=data):
            return updater.check_for_update("2026.1.1")

    def test_unreadable_response_gives_a_clear_error(self):
        with self.assertRaises(updater.UpdateError):
            self._check(b"<html>")

    def test_release_without_hash_is_skipped(self):
        releases = [
            self._release("2026.12.30", ""),
            self._release("2026.12.20", "a" * 64),
        ]
        with self.assertLogs(updater.log, "WARNING"):
            update = self._check(json.dumps(releases).encode())
        self.assertEqual("2026.12.20", update.version)


    def test_unverifiable_newest_release_is_not_reported_as_up_to_date(self):
        with self.assertLogs(updater.log, "WARNING"), self.assertRaises(updater.UpdateError):
            self._check(json.dumps([self._release("2026.12.30", "")]).encode())

    def test_network_failure_on_hash_does_not_offer_older_release(self):
        newest = self._release("2026.12.30", "")
        name = newest["assets"][0]["name"] + ".sha256"
        newest["assets"].append({"name": name, "browser_download_url": "https://github.com/x/" + name})
        releases = json.dumps([newest, self._release("2026.12.20", "a" * 64)]).encode()

        def fetch(url, cancellation=None):
            if url.endswith(".sha256"):
                raise updater.FetchError("réseau coupé")
            return releases

        with patch.object(updater, "_fetch_bytes", fetch), self.assertRaises(updater.FetchError):
            updater.check_for_update("2026.1.1")

    def test_terminate_does_not_wait_for_blocked_network(self):
        release = threading.Event()
        started = threading.Event()

        def blocked(*args, **kwargs):
            started.set()
            release.wait(10)

        manager = updater.UpdateManager()
        with patch.object(updater, "check_for_update", blocked):
            manager.check_async("1", lambda *args: None)
            self.assertTrue(started.wait(5))
            before = time.monotonic()
            manager.terminate()
            elapsed = time.monotonic() - before
            release.set()
        self.assertLess(elapsed, 1)


class InstallBundleTests(unittest.TestCase):

    def setUp(self):
        self.calls = []
        self.previous = types.SimpleNamespace(
            isPendingRemove=False, requestRemove=lambda: self.calls.append("remove")
        )
        self.bundle = types.SimpleNamespace(_installExceptions=[])
        for name, value in (
            ("_installed_addon", lambda: self.previous),
            ("_remove_stale_pending_install", lambda: None),
        ):
            patcher = patch.object(updater, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def _installer(self, addon, error=None):
        def install(bundle):
            self.calls.append("install")
            if error:
                bundle._installExceptions.append(error)
            return addon
        return install

    def test_old_version_is_removed_after_success(self):
        updater._install_bundle(self._installer(object()), self.bundle)
        self.assertEqual(["install", "remove"], self.calls)

    def test_old_version_is_kept_after_failure(self):
        for addon, error in ((None, OSError("disque plein")), (object(), OSError("onInstall")), (None, None)):
            with self.subTest(addon=addon, error=error):
                self.calls.clear()
                self.bundle._installExceptions = []
                with self.assertRaises(updater.UpdateError):
                    updater._install_bundle(self._installer(addon, error), self.bundle)
                self.assertEqual(["install"], self.calls)

    def test_refused_while_restart_is_pending(self):
        self.previous.isPendingRemove = True
        with self.assertRaises(updater.UpdateError):
            updater._install_bundle(self._installer(object()), self.bundle)
        self.assertEqual([], self.calls)

    def test_incompatible_bundle_is_refused(self):
        with self.assertRaises(updater.UpdateError):
            updater._check_bundle_compatibility(types.SimpleNamespace(isCompatible=False))
        updater._check_bundle_compatibility(types.SimpleNamespace(isCompatible=True))
        updater._check_bundle_compatibility(types.SimpleNamespace(
            isCompatible=False, canOverrideCompatibility=True, _hasOverriddenCompat=True
        ))


if __name__ == "__main__":
    unittest.main()
