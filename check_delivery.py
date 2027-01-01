"""Offline delivery checks for glTF 2.0. Python 3.9+; no dependencies."""
import argparse
import base64
import binascii
import json
import re
import stat
import struct
import sys
from pathlib import Path
from urllib.parse import unquote_to_bytes

JSON_LIMIT = 32 * 1024 * 1024
JSON_CHUNK = b"JSON"
BIN_CHUNK = b"BIN\0"
RESERVED_WINDOWS = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?\Z", re.I)


class Problem(ValueError):
    """First failed check: stable category, JSON location, short reason."""
    def __init__(self, code, where, reason):
        super().__init__(reason)
        self.code, self.where, self.reason = code, where, reason


def require(ok, code, where, reason):
    if not ok:
        raise Problem(code, where, reason)


def integer(value, where, minimum=0):
    require(type(value) is int and value >= minimum,
            "INTEGER", where, f"expected integer >= {minimum}")
    return value


def decode_json(raw):
    def pairs(items):
        d = {}
        for k, v in items:
            require(k not in d, "JSON", "$", "duplicate object key")
            d[k] = v
        return d

    def reject_constant(_):
        raise Problem("JSON", "$", "nonstandard number")

    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs,
                          parse_constant=reject_constant)
    except Problem:
        raise
    except (ValueError, RecursionError) as err:
        raise Problem("JSON", "$", "invalid or excessively nested UTF-8 JSON") from err


def load_document(path):
    suffix = path.suffix.lower()
    require(suffix in {".glb", ".gltf"}, "FORMAT", "$", "expected .glb or .gltf")
    # Refuse devices and named pipes before opening a file.
    mode = path.stat()
    require(stat.S_ISREG(mode.st_mode), "FILE", "$", "not a regular file")
    with path.open("rb") as f:
        if suffix == ".gltf":
            require(mode.st_size <= JSON_LIMIT, "LIMIT", "$", "JSON exceeds 32 MiB")
            return decode_json(f.read(JSON_LIMIT + 1)), None
        header = f.read(12)
        require(len(header) == 12, "GLB_HEADER", "$", "truncated header")
        magic, version, total = struct.unpack("<4sII", header)
        require(magic == b"glTF" and version == 2 and total == mode.st_size,
                "GLB_HEADER", "$", "bad magic, version or total byte length")
        idx, raw, binary = 0, None, None
        while f.tell() < total:
            chunk = f.read(8)
            require(len(chunk) == 8, "GLB_CHUNK", "$", "truncated chunk header")
            length, kind = struct.unpack("<I4s", chunk)
            start = f.tell()
            require(length % 4 == 0 and length <= total - start,
                    "GLB_CHUNK", "$", "unaligned or truncated chunk")
            require(idx != 0 or kind == JSON_CHUNK, "GLB_CHUNK", "$", "JSON must be first")
            if kind == JSON_CHUNK:
                require(idx == 0, "GLB_CHUNK", "$", "duplicate or misplaced JSON")
                require(length <= JSON_LIMIT, "LIMIT", "$", "JSON exceeds 32 MiB")
                raw = f.read(length)
            else:
                if kind == BIN_CHUNK:
                    require(idx == 1, "GLB_CHUNK", "$", "duplicate or misplaced BIN")
                    f.seek(start + max(0, length - 3))
                    binary = (length, f.read(min(3, length)))
                f.seek(start + length)
            idx += 1
        require(raw is not None, "GLB_CHUNK", "$", "missing JSON")
        return decode_json(raw), binary


def uri_size(uri, root, where):
    require(isinstance(uri, str) and uri and not re.search(r"[\ud800-\udfff]", uri),
            "URI", where, "expected valid nonempty Unicode URI")
    require(not re.search(r"%(?![0-9a-fA-F]{2})", uri), "URI", where, "bad percent encoding")
    if uri.lower().startswith("data:"):
        header, comma, value = uri.partition(",")
        require(comma == ",", "DATA_URI", where, "missing comma")
        payload = unquote_to_bytes(value)
        if header.lower().endswith(";base64"):
            try:
                payload = base64.b64decode(payload, validate=True)
            except (ValueError, binascii.Error) as err:
                raise Problem("DATA_URI", where, "invalid base64") from err
        return len(payload)
    # Raw query/fragment syntax is outside the portable delivery profile.
    # An escaped %23 is instead a literal, portable filename character.
    require("?" not in uri and "#" not in uri, "LOCAL_PATH", where,
            "expected portable relative path under asset directory")
    try:
        name = unquote_to_bytes(uri).decode("utf-8")
    except (UnicodeError, ValueError) as err:
        raise Problem("URI", where, "path is not UTF-8") from err
    parts = name.split("/")
    require(not name.startswith("/") and not re.search(r'[:\\?<>"|*\x00-\x1f\x7f]', name)
            and ".." not in parts and name not in {".", ""}, "LOCAL_PATH", where,
            "expected portable relative path under asset directory")
    # Keep ordinary URL dot segments and inner spaces, but check named
    # components before filesystem resolution on every operating system.
    require(all(p in {"", "."} or
                (not p.endswith((".", " ")) and not RESERVED_WINDOWS.fullmatch(p))
                for p in parts), "LOCAL_PATH", where, "non-portable Windows path component")
    try:
        target = (root / name).resolve(strict=True)
        require(target.is_relative_to(root), "LOCAL_PATH", where, "points outside asset directory")
        info = target.stat()
    except (OSError, RuntimeError) as err:
        raise Problem("RESOURCE", where, "local resource not found or inaccessible") from err
    require(stat.S_ISREG(info.st_mode), "RESOURCE", where, "not a regular resource file")
    return info.st_size


def objects(doc, key):
    values = doc.get(key, [])
    require(isinstance(values, list), "TYPE", key, "expected array")
    for i, v in enumerate(values):
        p = f"{key}[{i}]"
        require(isinstance(v, dict), "TYPE", p, "expected object")
        yield p, v


def validate(filename):
    path = Path(filename)
    doc, binary = load_document(path)
    require(isinstance(doc, dict) and isinstance(doc.get("asset"), dict)
            and doc["asset"].get("version") == "2.0", "VERSION", "asset.version",
            "expected glTF 2.0 asset")
    root = path.resolve().parent
    sizes, views = [], []
    for p, buf in objects(doc, "buffers"):
        size = integer(buf.get("byteLength"), p + ".byteLength", 1)
        if "uri" in buf:
            require(len(sizes) != 0 or binary is None, "BIN", p, "BIN supplied for external buffer")
            actual = uri_size(buf["uri"], root, p + ".uri")
            require(actual >= size, "BUFFER_SIZE", p, "resource shorter than declared byteLength")
        else:
            require(not sizes and binary is not None, "BIN", p, "missing embedded storage")
            actual, tail = binary
            delta = actual - size
            require(0 <= delta <= 3, "BIN", p, "wrong BIN size or excessive padding")
            require(not delta or tail[-delta:] == b"\0" * delta, "BIN", p, "nonzero BIN padding")
        sizes.append(size)
    require(binary is None or sizes, "BIN", "buffers", "BIN chunk without buffer")
    for p, view in objects(doc, "bufferViews"):
        index = integer(view.get("buffer"), p + ".buffer")
        require(index < len(sizes), "BUFFER_INDEX", p, "buffer index out of range")
        offset = integer(view.get("byteOffset", 0), p + ".byteOffset")
        length = integer(view.get("byteLength"), p + ".byteLength", 1)
        require(offset + length <= sizes[index], "VIEW_RANGE", p, "bufferView exceeds declared buffer")
        views.append(length)
    images = 0
    for p, im in objects(doc, "images"):
        require(("uri" in im) != ("bufferView" in im), "IMAGE", p, "expected URI or bufferView, not both")
        if "uri" in im:
            require(uri_size(im["uri"], root, p + ".uri") > 0, "IMAGE", p, "empty image resource")
        else:
            idx = integer(im["bufferView"], p + ".bufferView")
            require(idx < len(views), "VIEW_INDEX", p, "image bufferView index out of range")
            require(isinstance(im.get("mimeType"), str) and im["mimeType"].startswith("image/"),
                    "IMAGE", p, "bufferView image needs image MIME type")
        images += 1
    return {"ok": True, "buffers": len(sizes), "bufferViews": len(views), "images": images}


def main(argv=None):
    cli = argparse.ArgumentParser(description="Check a local glTF/GLB delivery, offline.")
    cli.add_argument("asset", help=".gltf or .glb")
    cli.add_argument("--json", action="store_true", help="machine-readable result")
    args = cli.parse_args(argv)
    try:
        result = validate(args.asset)
    except Problem as err:
        result = {"ok": False, "code": err.code, "where": err.where, "reason": err.reason}
    except (OSError, RuntimeError) as err:
        result = {"ok": False, "code": "FILE", "where": "$", "reason": type(err).__name__}
    if args.json:
        print(json.dumps(result, sort_keys=True))
    elif result["ok"]:
        print("PASS: {buffers} buffer(s), {bufferViews} view(s), {images} image(s)".format(**result))
    else:
        print("FAIL {code} at {where}: {reason}".format(**result))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
