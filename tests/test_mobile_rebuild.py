"""Offline guardrails for Android recovery. No phone or installed keys used."""
import hashlib
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile
from xml.etree import ElementTree

from mobile import rebuild


class Rebuild(unittest.TestCase):
    def test_comparison_build_matches_manifest(self):
        root = Path(rebuild.__file__).parent / 'android'
        source = (root/'src/local/straplab/phone/PixelStore.java').read_text()
        manifest = root/'AndroidManifest.xml'
        rebuild.build.check_report_build(manifest, source)
        for stale in (source.replace('REPORT_BUILD = ', 'REPORT_BUILD = 99'),
                      source.replace('put(REPORT_BUILD)', 'put(25)')):
            with self.assertRaisesRegex(ValueError, 'comparison build'):
                rebuild.build.check_report_build(manifest, stale)

    def test_every_history_session_reaches_the_hold(self):
        # StrapReader needs Android to run. A dropped call would silence the card.
        source = (Path(rebuild.__file__).parent/'android/src/local/straplab/phone/StrapReader.java').read_text()
        ends = source.count('store.stats.transferEnded(')
        self.assertEqual((ends, source.count('store.hold.ended(')), (2, 2))
        self.assertEqual(source.count('store.hold.clear()'), 1)

    def test_distribution_uses_manifest_version(self):
        manifest = Path(rebuild.__file__).parent / 'android/AndroidManifest.xml'
        version = ElementTree.parse(manifest).getroot().get(
            '{http://schemas.android.com/apk/res/android}versionName')
        expected = f'Strap-Lab-Pixel-{version}.zip'
        self.assertEqual(rebuild.setup_phone.RELEASE, expected)
        target = self.root / 'instructions.html'
        rebuild.setup_phone.write_page(target, '1234567890', 1800000000, 'a'*64)
        self.assertIn(expected, target.read_text())

    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.base = self.root/'base'
        self.phone = self.base/'Phone'
        self.phone.mkdir(parents=True)
        self.output = self.root/'release'
        (self.base/'collection-start').write_text('1700000000')
        for name in rebuild.SIGNING + rebuild.TLS:
            (self.phone/name).write_bytes(b'test-only')
        self.apk(self.phone)

    @staticmethod
    def apk(phone):
        with zipfile.ZipFile(phone/rebuild.bridge.APK, 'w') as archive:
            archive.writestr('res/raw/strap_ca.pem', b'test-only')
            archive.writestr('assets/hosts.txt', 'https://test.local:28443\n')
            archive.writestr('assets/cutoff.txt', '1700000000000')
            archive.writestr('classes.dex', b'test-only')

    @staticmethod
    def sdk(root, archives):
        fake = root/'sdk/build-tools/test'
        fake.mkdir(parents=True)
        (fake/'aapt2').touch()
        return root/'sdk'

    def simulate(self, candidate):
        with patch.object(rebuild, 'check_tls', return_value='test.local'), \
                patch.object(rebuild.shutil, 'which', return_value='tool'), \
                patch.object(rebuild, 'sdk_files', side_effect=self.sdk), \
                patch.object(rebuild.build, 'build', side_effect=lambda sdk, phone: self.apk(phone)), \
                patch.object(rebuild, 'identity', side_effect=[('original', 3), candidate]):
            return rebuild.rebuild(self.base, self.output)

    def test_existing_identity_and_destinations_preserved(self):
        for target in (self.output, self.base/'unexpected', self.phone):
            with self.assertRaises(ValueError):
                rebuild.rebuild(self.base, target, fresh=True)
        self.assertFalse(self.output.exists())
        self.output.mkdir()
        with self.assertRaises(ValueError):
            rebuild.rebuild(self.base, self.output)

    def test_mismatch_and_downgrade(self):
        for candidate in (('other', 3), ('original', 2)):
            with self.assertRaisesRegex(ValueError, 'signer changed'):
                self.simulate(candidate)
            self.assertFalse(self.output.exists())
        (self.phone/'strap-ca.pem').write_bytes(b'wrong')
        with self.assertRaisesRegex(ValueError, 'trust anchor'):
            self.simulate(('original', 3))

    def test_public_package_only(self):
        original = {f.name: f.read_bytes() for f in self.phone.iterdir()}
        checksum = self.simulate(('original', 3))
        self.assertEqual(original, {f.name: f.read_bytes() for f in self.phone.iterdir()})
        self.assertEqual({f.name for f in self.output.iterdir()},
                         {rebuild.bridge.APK, rebuild.setup_phone.RELEASE})
        with zipfile.ZipFile(self.output/rebuild.setup_phone.RELEASE) as release:
            self.assertEqual(set(release.namelist()), {'SHA256.txt', 'Install.txt', rebuild.bridge.APK})
            self.assertEqual(checksum, hashlib.sha256(release.read(rebuild.bridge.APK)).hexdigest())
        self.assertEqual(self.output.stat().st_mode & 0o077, 0)
        self.assertEqual((self.output/rebuild.bridge.APK).stat().st_mode & 0o077, 0)

    def test_bad_sdk_never_extracted(self):
        (self.root/rebuild.PLATFORM).write_bytes(b'wrong')
        with self.assertRaisesRegex(ValueError, 'checksum mismatch'):
            rebuild.sdk_files(self.root, self.root)
        self.assertEqual(list((self.root/'sdk').iterdir()), [])

    def test_no_secret_symlinks(self):
        os.symlink(self.phone/'signing.p12', self.root/'link')
        with self.assertRaises(ValueError):
            rebuild.copy_private(self.root/'link', self.root/'out')
        self.assertFalse((self.root/'out').exists())
