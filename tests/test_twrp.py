"""pack-twrp: zip layout, script syntax, payload round trip, and runs of the generated
installer against plain files that stand in for the phone's partitions."""
import gzip, hashlib, os, shutil, struct, subprocess, sys, tempfile, unittest, zipfile
from unittest import mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from superkit import avb, twrp  # noqa: E402

PROJ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP_ROOT = os.path.join(PROJ, "work", "tmp", "twrp-tests")


def vbmeta_bytes(flags):
    header = struct.pack(avb.VBMETA_HEADER_FORMAT, b"AVB0", 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
                         0, flags, 0, b"test")
    return header + b"\0" * 512


class TmpDirTest(unittest.TestCase):
    def setUp(self):
        os.makedirs(TMP_ROOT, exist_ok=True)
        self.tmp = tempfile.mkdtemp(prefix="t-", dir=TMP_ROOT)

    def tearDown(self):
        if not os.environ.get("SUPERKIT_KEEP_TMP"):
            shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, name, data):
        path = os.path.join(self.tmp, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(data)
        return path


class PackTwrpTests(TmpDirTest):
    def test_zip_round_trip(self):
        img = os.path.join(self.tmp, "super.img")
        data = (bytes(range(256)) * 16) + b"\0" * (12 << 20) + os.urandom(1 << 20) + b"\0" * ((4 << 20) - 4096)
        with open(img, "wb") as f:
            f.write(data)
        self.assertEqual(len(data) % 4096, 0)
        vb = self.write("vbmeta.img", vbmeta_bytes(3))
        res = twrp.pack_twrp(img, self.tmp, vbmeta=vb, name="test", level=1)
        self.assertTrue(os.path.exists(res["zip"]))
        self.assertEqual(res["sha256"], hashlib.sha256(data).hexdigest())
        with zipfile.ZipFile(res["zip"]) as zf:
            names = set(zf.namelist())
            self.assertEqual(names, {"META-INF/com/google/android/update-binary",
                                     "META-INF/com/google/android/updater-script",
                                     "super.sha256", "super.img.gz", "vbmeta.img"})
            self.assertEqual(gzip.decompress(zf.read("super.img.gz")), data)
            self.assertEqual(zf.read("vbmeta.img")[:4], b"AVB0")
            script = zf.read("META-INF/com/google/android/update-binary").decode()
            self.assertIn("EXPECTED_SIZE=%d" % len(data), script)
            self.assertIn("EXPECTED_SHA=%s" % res["sha256"], script)
            self.assertNotRegex(script, "@[A-Z]+@")
            self.assertNotIn("$((", script)  # mksh in TWRP has 32-bit arithmetic: 6120 MiB came out as 2024
            self.assertIn("Writing super (%d MiB" % (len(data) >> 20), script)
            self.assertIn("DD_COUNT=%d" % (len(data) // (4 << 20)), script)
            for e in zf.infolist():
                self.assertEqual(e.compress_type, zipfile.ZIP_STORED)
            sp = os.path.join(self.tmp, "update-binary")
            with open(sp, "w") as f:
                f.write(script)
        rc = subprocess.run(["sh", "-n", sp], stderr=subprocess.PIPE)
        self.assertEqual(rc.returncode, 0, rc.stderr.decode())
        # a size that is not a 4 MiB multiple falls back to 4 KiB blocks
        img2 = os.path.join(self.tmp, "odd.img")
        with open(img2, "wb") as f:
            f.write(b"x" * (4096 * 3))
        res2 = twrp.pack_twrp(img2, self.tmp, name="odd", level=1)
        self.assertEqual(res2["dd"], "bs=4096 count=3")

    def test_rejects_unaligned(self):
        img = os.path.join(self.tmp, "bad.img")
        with open(img, "wb") as f:
            f.write(b"x" * 5000)
        with self.assertRaises(twrp.TwrpError):
            twrp.pack_twrp(img, self.tmp, name="bad")

    def test_bad_vbmeta_is_refused_before_the_slow_part(self):
        img = self.write("super.img", b"x" * 4096)
        out = os.path.join(self.tmp, "out")
        with mock.patch.object(twrp, "gzip_file", side_effect=AssertionError("started packing")):
            with self.assertRaises(OSError):
                twrp.pack_twrp(img, out, vbmeta=os.path.join(self.tmp, "missing.img"), name="x")
            with self.assertRaisesRegex(twrp.TwrpError, "not a vbmeta image"):
                twrp.pack_twrp(img, out, vbmeta=self.write("junk.img", b"junk" * 200), name="x")
            for flags in (0, 1):
                with self.assertRaisesRegex(twrp.TwrpError, "still has verification enabled"):
                    twrp.pack_twrp(img, out, vbmeta=self.write("stock.img", vbmeta_bytes(flags)), name="x")
        self.assertFalse(os.path.exists(out))

    def test_failed_run_leaves_no_zip_and_keeps_the_old_one(self):
        img = self.write("super.img", b"x" * 4096)
        vb = self.write("vbmeta.img", vbmeta_bytes(3))
        out = os.path.join(self.tmp, "out")
        old = self.write("out/TWRP_super_x.zip", b"earlier zip")
        real_write = zipfile.ZipFile.write

        def broken_write(zf, path, arcname=None, *args):
            if arcname == "vbmeta.img":
                raise OSError("disk full")
            return real_write(zf, path, arcname, *args)

        with mock.patch.object(zipfile.ZipFile, "write", broken_write), self.assertRaises(OSError):
            twrp.pack_twrp(img, out, vbmeta=vb, name="x", level=1)
        self.assertEqual(os.listdir(out), ["TWRP_super_x.zip"])
        with open(old, "rb") as f:
            self.assertEqual(f.read(), b"earlier zip")
        twrp.pack_twrp(img, out, vbmeta=vb, name="x", level=1)
        self.assertEqual(os.listdir(out), ["TWRP_super_x.zip"])
        self.assertTrue(zipfile.is_zipfile(old))


@unittest.skipUnless(all(shutil.which(t) for t in ("sh", "unzip", "gzip", "dd", "sha256sum", "awk")), "needs unzip")
class InstallerTests(TmpDirTest):
    """Set SUPERKIT_TEST_SHELL to try another shell, e.g. dash or mksh."""

    SHELL = os.environ.get("SUPERKIT_TEST_SHELL", "sh").split()

    def setUp(self):
        super().setUp()
        self.image = os.urandom(8 << 20)
        self.vbmeta = vbmeta_bytes(3)
        self.zip = twrp.pack_twrp(self.write("super.img", self.image), self.tmp,
                                  vbmeta=self.write("vbmeta.img", self.vbmeta), name="t", level=1)["zip"]
        self.super = self.write("by-name/super", b"\1" * len(self.image))
        self.vb = self.write("by-name/vbmeta", b"\2" * len(self.vbmeta))
        self.write("mounts", b"")
        self.stub("blockdev", 'stat -c %s "$2"')
        self.stub("getprop", "echo a13ve")
        self.stub("umount", "exit 0")

    def stub(self, name, body):
        os.chmod(self.write("bin/" + name, ("#!/bin/sh\n%s\n" % body).encode()), 0o755)

    def install(self):
        with zipfile.ZipFile(self.zip) as zf:
            script = zf.read("META-INF/com/google/android/update-binary").decode()
        for path, here in (("/dev/block/by-name", "by-name"), ("/proc/mounts", "mounts"), ("/tmp/superkit-dd.log", "dd.log")):
            self.assertIn(path, script)
            script = script.replace(path, os.path.join(self.tmp, here))
        r, w = os.pipe()
        try:
            env = dict(os.environ, PATH=os.path.join(self.tmp, "bin") + os.pathsep + os.environ["PATH"])
            p = subprocess.run([*self.SHELL, self.write("update-binary", script.encode()), "3", str(w), self.zip],
                               pass_fds=[w], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
        finally:
            os.close(w)
            with os.fdopen(r, "rb") as f:
                shown = f.read().decode()
        return p.returncode, shown.replace("ui_print ", "")

    def content(self, path):
        with open(path, "rb") as f:
            return f.read()

    def test_success(self):
        rc, shown = self.install()
        self.assertEqual(rc, 0, shown)
        self.assertEqual(self.content(self.super), self.image)
        self.assertEqual(self.content(self.vb), self.vbmeta)
        for text in ("Writing super (8 MiB", "super verified OK", "vbmeta written", "Done. Reboot to system now"):
            self.assertIn(text, shown)

    def test_abort_before_writing(self):
        self.write("by-name/super", b"\1" * 4096)
        rc, shown = self.install()
        self.assertEqual(rc, 1)
        self.assertIn("wrong device?", shown)
        self.assertIn("Nothing was changed", shown)
        self.assertNotIn("Do NOT reboot", shown)
        self.assertEqual(self.content(self.super), b"\1" * 4096)
        self.assertEqual(self.content(self.vb), b"\2" * len(self.vbmeta))

    def check_incomplete(self, reason):
        rc, shown = self.install()
        self.assertEqual(rc, 1)
        self.assertIn(reason, shown)
        self.assertIn("Do NOT reboot to system", shown)
        self.assertNotIn("Nothing was changed", shown)
        self.assertNotIn("Done.", shown)
        self.assertEqual(self.content(self.vb), b"\2" * len(self.vbmeta))

    def test_write_error(self):
        self.stub("dd", "echo 'dd: I/O error' >&2; exit 1")
        self.check_incomplete("write failed")

    def test_damaged_payload(self):
        with zipfile.ZipFile(self.zip) as zf:
            at = zf.getinfo("super.img.gz").header_offset + (4 << 20)
        with open(self.zip, "r+b") as f:
            f.seek(at)
            f.write(b"\0" * 4096)
        self.check_incomplete("verification FAILED")

    def test_vbmeta_not_written(self):
        os.unlink(self.vb)
        rc, shown = self.install()
        self.assertEqual(rc, 1)
        self.assertEqual(self.content(self.super), self.image)
        self.assertIn("vbmeta partition not found", shown)
        self.assertNotIn("Done.", shown)


if __name__ == "__main__":
    unittest.main()
