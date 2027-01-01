import json
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from urllib.parse import quote

from check_delivery import validate, Problem


def chunk(kind, raw):
    return struct.pack("<I4s", len(raw), kind) + raw


def glb(*chunks):
    raw = b"".join(chunks)
    return struct.pack("<4sII", b"glTF", 2, 12 + len(raw)) + raw


def jchunk(doc):
    raw = json.dumps(doc).encode()
    return chunk(b"JSON", raw + b" " * (-len(raw) % 4))


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "asset"
        self.root.mkdir()
        self.asset = self.root / "item.gltf"
        self.doc = {"asset": {"version": "2.0"}}
        self.buf = {"byteLength": 4, "uri": "data:application/octet-stream;base64,QUJDRA=="}
        self.view = {"buffer": 0, "byteLength": 4}

    def write(self, **kwargs):
        self.asset.write_text(json.dumps({**self.doc, **kwargs}), encoding="utf-8")
        return self.asset

    def write_glb(self, raw):
        p = self.asset.with_suffix(".glb")
        p.write_bytes(raw)
        return p

    def fail_with(self, code, path):
        with self.assertRaises(Problem) as c:
            validate(path)
        self.assertEqual(c.exception.code, code)

    def test_minimal(self):
        self.assertTrue(validate(self.write())["ok"])

    def test_version(self):
        self.fail_with("VERSION", self.write(asset={"version": "1.0"}))

    def test_duplicates(self):
        self.asset.write_text('{"asset":{},"asset":{"version":"2.0"}}')
        self.fail_with("JSON", self.asset)

    def test_invalid_unicode(self):
        self.fail_with("URI", self.write(images=[{"uri": "data:," + chr(0xd800)}]))

    def test_array(self):
        self.fail_with("TYPE", self.write(buffers={}))
        self.fail_with("TYPE", self.write(images=[None]))

    def test_external_percent_encoded(self):
        (self.root / "a b.bin").write_bytes(b"012345")
        self.assertTrue(validate(self.write(buffers=[{**self.buf, "uri": "a%20b.bin"}]))["ok"])

    def test_external_empty(self):
        (self.root / "empty").touch()
        self.fail_with("IMAGE", self.write(images=[{"uri": "empty"}]))

    def test_external_missing(self):
        self.fail_with("RESOURCE", self.write(buffers=[{**self.buf, "uri": "missing.bin"}]))

    def test_external_dir(self):
        (self.root / "images").mkdir()
        self.fail_with("RESOURCE", self.write(images=[{"uri": "images"}]))

    def test_symlink(self):
        outside = self.root.parent / "outside"
        outside.write_bytes(b"123")
        try:
            (self.root / "indirect").symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks unavailable")
        self.fail_with("LOCAL_PATH", self.write(images=[{"uri": "indirect"}]))

    def test_paths(self):
        for uri in ("../outside", "%2e%2e/outside", "/not-local", "//domain/x", "C:/file",
                    "https://example.invalid/a.png", "a%5cb", "a?version=1", "a#frag",
                    "data.bin:other", "a%00b"):
            with self.subTest(uri=uri):
                self.fail_with("LOCAL_PATH", self.write(images=[{"uri": uri}]))

    def test_escaped_literal_hash_and_single_decode(self):
        for name, uri in (("model #1.bin", "model%20%231.bin"),
                          ("literal%23.bin", "literal%2523.bin"),
                          ("#mesh.bin", "%23mesh.bin")):
            with self.subTest(name=name):
                (self.root / name).write_bytes(b"ABCD")
                self.assertTrue(validate(self.write(buffers=[{**self.buf, "uri": uri}]))["ok"])

    def test_raw_query_and_fragment_unchanged(self):
        (self.root / "mesh#one.bin").write_bytes(b"ABCD")
        for uri in ("mesh#one.bin", "mesh%23one.bin#frag", "mesh%23one.bin?q=1"):
            with self.subTest(uri=uri):
                self.fail_with("LOCAL_PATH", self.write(buffers=[{**self.buf, "uri": uri}]))
        self.assertTrue(validate(self.write(buffers=[{**self.buf, "uri": "mesh%23one.bin"}]))["ok"])

    def test_portable_windows_device_components(self):
        names = ["CON", "prn.bin", "AuX.png", "nul.tar.gz", "COM1.bin", "LPT9.png"]
        names += [p + d + ".bin" for p in ("COM", "lpt") for d in ("¹", "²", "³")]
        for name in names:
            for dest in (name, "textures/" + name, name + "/mesh.bin"):
                with self.subTest(dest=dest):
                    self.fail_with("LOCAL_PATH", self.write(images=[{"uri": quote(dest, safe="/")}]))

    def test_portable_forbidden_characters_and_endings(self):
        for name in ("bad<name.bin", "bad>name.bin", 'bad"name.bin',
                     "bad|name.bin", "bad*name.bin", "bad?name.bin",
                     "mesh.bin ", "mesh.bin.", "bad /mesh.bin", "bad./mesh.bin"):
            with self.subTest(name=name):
                self.fail_with("LOCAL_PATH", self.write(buffers=[{**self.buf, "uri": quote(name, safe="/")}]))

    @unittest.skipIf(sys.platform == "win32", "Windows cannot create these ordinary filenames")
    def test_existing_unportable_files_on_posix(self):
        for name in ("aux.bin", "COM¹.bin", "bad|file.bin", "trailing.bin "):
            with self.subTest(name=name):
                (self.root / name).write_bytes(b"ABCD")
                self.fail_with("LOCAL_PATH", self.write(buffers=[{**self.buf, "uri": quote(name)}]))
        folder = self.root / "trailing."
        folder.mkdir()
        (folder / "mesh.bin").write_bytes(b"ABCD")
        self.fail_with("LOCAL_PATH", self.write(buffers=[{**self.buf, "uri": "trailing./mesh.bin"}]))

    def test_portable_nearby_names_and_dot_segment(self):
        for name in ("console.bin", "COM10.bin", "LPT10.bin", "guide¹.bin",
                     "COM⁴.bin", "name .bin", "a b.bin", ".hidden.bin", "grande_sphère.bin"):
            with self.subTest(name=name):
                (self.root / name).write_bytes(b"ABCD")
                self.assertTrue(validate(self.write(buffers=[{**self.buf, "uri": "./" + quote(name)}]))["ok"])

    def test_encoded_traversal_and_rooted_paths_still_rejected(self):
        (self.root.parent / "outside.bin").write_bytes(b"ABCD")
        for uri in ("%2e%2e/outside.bin", "folder%2F%2e%2e%2Foutside.bin",
                    "%2foutside.bin", "%2F%2Fhost/mesh.bin", "folder/%2E%2E%2Fmesh.bin"):
            with self.subTest(uri=uri):
                self.fail_with("LOCAL_PATH", self.write(buffers=[{**self.buf, "uri": uri}]))
        # Decode once: a literal percent sequence is an ordinary local name.
        folder = self.root / "%2e%2e"
        folder.mkdir(); (folder / "mesh.bin").write_bytes(b"ABCD")
        self.assertTrue(validate(self.write(buffers=[{**self.buf, "uri": "%252e%252e/mesh.bin"}]))["ok"])

    def test_invalid_pct(self):
        self.fail_with("URI", self.write(images=[{"uri": "a%Qx"}]))
        self.fail_with("URI", self.write(images=[{"uri": "%ff"}]))

    def test_valid_data_and_view(self):
        self.assertTrue(validate(self.write(buffers=[self.buf], bufferViews=[self.view]))["ok"])

    def test_plain_data_uri(self):
        self.assertTrue(validate(self.write(buffers=[{**self.buf, "uri": "data:,%00%01%02%03"}]))["ok"])

    def test_data_errors(self):
        for uri in ("data:no-comma", "data:;base64,??"):
            with self.subTest(uri=uri):
                self.fail_with("DATA_URI", self.write(images=[{"uri": uri}]))

    def test_buffer_size(self):
        self.fail_with("BUFFER_SIZE", self.write(buffers=[{**self.buf, "byteLength": 5}]))

    def test_missing_storage(self):
        self.fail_with("BIN", self.write(buffers=[{"byteLength": 1}]))

    def test_view_index(self):
        self.fail_with("BUFFER_INDEX", self.write(bufferViews=[self.view]))

    def test_view_range(self):
        self.fail_with("VIEW_RANGE", self.write(buffers=[self.buf], bufferViews=[{**self.view, "byteOffset": 1}]))

    def test_integer_type(self):
        for value in (True, -1, 0, "3", 3.0):
            with self.subTest(value=value):
                self.fail_with("INTEGER", self.write(buffers=[{**self.buf, "byteLength": value}]))

    def test_embedded_image(self):
        self.assertEqual(validate(self.write(buffers=[self.buf], bufferViews=[self.view],
                                             images=[{"bufferView": 0, "mimeType": "image/png"}]))["images"], 1)

    def test_bad_image(self):
        self.fail_with("VIEW_INDEX", self.write(images=[{"bufferView": 0, "mimeType": "image/png"}]))
        self.fail_with("IMAGE", self.write(buffers=[self.buf], bufferViews=[self.view], images=[{"bufferView": 0}]))
        self.fail_with("IMAGE", self.write(images=[{"bufferView": 0, "uri": "a"}]))

    def test_glb_padding(self):
        for n in (1, 2, 3, 4):
            doc = {**self.doc, "buffers": [{"byteLength": n}]}
            self.assertTrue(validate(self.write_glb(glb(jchunk(doc), chunk(b"BIN\0", b"B"*n+b"\0"*(4-n)))))["ok"])

    def test_glb_unknown_chunk(self):
        self.assertTrue(validate(self.write_glb(glb(jchunk(self.doc), chunk(b"FUTR", b"1234"))))["ok"])

    def test_glb_header(self):
        raw = glb(jchunk(self.doc))
        for bad in (b"glTF", b"GLTF"+raw[4:], raw[:4]+struct.pack("<I",1)+raw[8:], raw+b"x"):
            self.fail_with("GLB_HEADER", self.write_glb(bad))

    def test_glb_invalid_chunks(self):
        for raw in (glb(), glb(b"1234"), glb(chunk(b"JSON", b"()")), glb(chunk(b"FUTR", b"")),
                    glb(jchunk(self.doc), jchunk(self.doc)), glb(struct.pack("<I4s",16,b"JSON")+b"1234"),
                    glb(jchunk(self.doc), chunk(b"FUTR",b""), chunk(b"BIN\0", b"1234"))):
            self.fail_with("GLB_CHUNK", self.write_glb(raw))

    def test_glb_bin_size(self):
        doc = {**self.doc, "buffers":[{"byteLength": 3}]}
        for data in (b"", b"abcd", b"abcdefgh"):
            self.fail_with("BIN", self.write_glb(glb(jchunk(doc), chunk(b"BIN\0", data))))

    def test_glb_unused_bin(self):
        self.fail_with("BIN", self.write_glb(glb(jchunk(self.doc), chunk(b"BIN\0", b"abcd"))))

    def test_cli(self):
        cli = Path(__file__).with_name("check_delivery.py")
        for p, rc in ((self.write(), 0), (self.root/"absent.gltf", 1)):
            run = subprocess.run([sys.executable, str(cli), "--json", str(p)], capture_output=True, text=True)
            self.assertEqual(run.returncode, rc)
            self.assertEqual(json.loads(run.stdout)["ok"], not rc)


if __name__ == "__main__":
    unittest.main()
