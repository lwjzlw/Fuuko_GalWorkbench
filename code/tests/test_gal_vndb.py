"""In-memory HTTP responses and temporary associations only. No network."""
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gal_vndb as v


THUMB = "https://t.vndb.org/cv.t/23/123.jpg"
SAFE = dict(id="cv123", thumbnail=THUMB, sexual=0, violence=0.0, votecount=3)
ENTRY = dict(id="v15", title="月の岬", alttitle="Moon cape", titles=[dict(title="月の岬", latin="Tsuki")],
             developers=[dict(name="Blue", original="あお")], aliases=["岬", "岬"],
             released="2024-06-01", rating=82.3, votecount=55, length=3, length_minutes=123,
             image=SAFE, description="剧透信息", tags=["结局"])


def jpeg(size=(16, 24)):
    data = BytesIO()
    Image.new("RGB", size, "#48786e").save(data, "JPEG")
    return data.getvalue()


class Reply(BytesIO):
    def __init__(self, value, status=200, headers=None, close=False):
        data = value if isinstance(value, bytes) else json.dumps(value).encode()
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data)), "Content-Type": "application/json; charset=utf-8",
                        **(headers or {})}
        self.status = status
        self.will_close = close

    def getheader(self, key, default=None):
        return self.headers.get(key, default)


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.factory = self.enterContext(patch.object(v.http.client, "HTTPSConnection"))
        self.enterContext(patch.object(v, "_API", v._Site("api.vndb.org")))
        self.enterContext(patch.object(v, "_IMAGES", v._Site("t.vndb.org")))
        self.connection = self.factory.return_value

    def reply(self, payload, **kwargs):
        self.connection.getresponse.return_value = Reply(payload, **kwargs)

    def body(self):
        args, kwargs = self.connection.request.call_args
        self.assertEqual(args, ("POST", "/kana/vn"))
        self.assertEqual(set(kwargs["headers"]), {"Accept", "Content-Type", "User-Agent", "Accept-Encoding"})
        return json.loads(kwargs["body"])

    def test_combined_search_selects_only_metadata(self):
        self.reply(dict(results=[ENTRY], more=True))
        data, more = v.query(["MOON.", "anemoi", "MOON."], page=2)
        self.assertTrue(more)
        self.assertEqual(self.connection.request.call_count, 1)
        self.factory.assert_called_once_with("api.vndb.org", timeout=25)
        params = self.body()
        self.assertEqual(params["filters"], ["or", ["search", "=", "MOON."], ["search", "=", "anemoi"]])
        self.assertEqual((params["page"], params["results"]), (2, 100))
        self.assertNotIn("description", params["fields"])
        self.assertNotIn("image.url", params["fields"])
        self.assertEqual(data, [dict(id="v15", title="月の岬", alttitle="Moon cape", titles=["月の岬", "Tsuki"],
                                     developers=["Blue", "あお"], aliases=["岬"], released="2024-06-01",
                                     rating=82.3, votecount=55, length=3, length_minutes=123, image=SAFE)])

    def test_exact_pairs_producer_and_connection_reuse(self):
        for terms, filters in [
            (["v15", "v17"], ["or", ["id", "=", "v15"], ["id", "=", "v17"]]),
            (["p24"], ["developer", "=", ["id", "=", "p24"]]),
            (["v15"], ["id", "=", "v15"]),
            (["Fate/stay night"], ["search", "=", "Fate/stay night"]),
        ]:
            self.reply(dict(results=[], more=False))
            self.assertEqual(v.query(terms), ([], False))
            self.assertEqual(self.body()["filters"], filters)
        self.assertEqual(self.factory.call_count, 1)
        self.assertEqual(self.connection.request.call_count, 4)

    def test_private_paths_and_invalid_inputs_are_not_sent(self):
        for bad in [[], "a", ["p24", "v15"], ["p24", "p25"], ["a"]*101, ["  "], ["x\r\ny"], [True],
                    [r"C:\games\title.exe"], ["D:/stuff"], ["//server/path"], ["https://example.invalid/"]]:
            with self.assertRaises(v.VNDBError):
                v.query(bad)
        with self.assertRaises(v.VNDBError):
            v.query(["abc"], page=True)
        self.factory.assert_not_called()

    def test_429_and_redirects_do_not_retry_or_forward_credentials(self):
        self.reply(b"not for display", status=429, headers={"Retry-After": "17"})
        with self.assertRaises(v.VNDBError) as raised:
            v.query(["v15"])
        self.assertEqual((raised.exception.status, raised.exception.retry_after), (429, 17))
        self.assertNotIn("not for display", str(raised.exception))
        self.reply(b"", status=302, headers={"Location": "https://example.invalid/x.jpg"})
        with self.assertRaises(v.VNDBError) as raised:
            v.fetch_cover(ENTRY)
        self.assertEqual(raised.exception.status, 302)
        self.assertEqual(self.connection.request.call_count, 2)
        self.assertEqual([c.args[0] for c in self.factory.call_args_list], ["api.vndb.org", "t.vndb.org"])

    def test_unexpected_shapes_and_untrusted_numbers(self):
        for bad in [b"{", [], dict(more="yes", results=[]), dict(results=[{"id":"v../x"}], more=False)]:
            self.reply(bad)
            with self.assertRaises(v.VNDBError):
                v.query(["v15"])
        self.reply(dict(more=False, results=[dict(ENTRY, rating=101, votecount=True, length=9,
                                                   length_minutes=-1, aliases=["ok", "\n", {}, 1])]))
        item = v.query(["v15"])[0][0]
        self.assertEqual((item["rating"], item["votecount"], item["length"], item["length_minutes"], item["aliases"]),
                         (None, 0, None, None, ["ok"]))

    def test_invalid_cover_metadata_is_filtered_before_get(self):
        invalid = [None, {}, dict(SAFE, id="cv124"), dict(SAFE, id="../123"), dict(SAFE, votecount=0),
                   dict(SAFE, votecount=True), dict(SAFE, sexual=0.1), dict(SAFE, sexual=False),
                   dict(SAFE, violence=0.1), dict(SAFE, violence=None)]
        invalid.extend(dict(SAFE, thumbnail=url) for url in [
            THUMB.replace("https", "http"), THUMB.replace("cv.t", "cv"), THUMB.replace("org", "org.invalid"),
            THUMB + "?q=1", THUMB + "#a", THUMB.replace("/23/", "/../"), THUMB + "\n"])
        self.reply(dict(more=False, results=[dict(ENTRY, image=v) for v in invalid]))
        self.assertTrue(all(i["image"] is None for i in v.query(["v15"])[0]))
        for value in invalid:
            with self.assertRaises(v.VNDBError):
                v.fetch_cover(dict(ENTRY, image=value))
        self.assertEqual(self.connection.request.call_count, 1)

    def test_only_bounded_real_thumbnail_jpeg(self):
        raw = jpeg()
        for payload, fields in [(raw, {"Content-Type": "text/html"}), (raw, {"Content-Length": "3"}),
                                (raw, {"Content-Length": "9999999999"}), (raw, {"Content-Encoding": "gzip"}),
                                (b"\xff\xd8\xff" + b"nonsense"*30 + b"\xff\xd9", {}), (jpeg((1030, 2)), {}),
                                (raw[:-2], {})]:
            self.reply(payload, headers={"Content-Type":"image/jpeg", **fields})
            with self.assertRaises(v.VNDBError):
                v.fetch_cover(ENTRY)
        self.reply(raw, headers={"Content-Type": "image/jpeg"})
        self.assertEqual(v.fetch_cover(ENTRY), raw)
        self.assertEqual(self.connection.request.call_args.args, ("GET", "/cv.t/23/123.jpg"))

    def test_timeout_no_retry(self):
        self.connection.request.side_effect = TimeoutError("private detail")
        with self.assertRaises(v.VNDBError) as error:
            v.query(["v15"])
        self.assertNotIn("private", str(error.exception))
        self.assertEqual(self.connection.request.call_count, 1)


class LocalCacheTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())) / "synthetic"
        self.store = v.Store(self.root)

    def test_empty_read_no_side_effect_and_canonical_metadata(self):
        self.assertIsNone(self.store.get("test"))
        self.assertEqual(self.store.items(), {})
        self.assertIsNone(self.store.cover(ENTRY))
        self.assertFalse(self.root.exists())
        self.store.set("test", dict(ENTRY, source="manual", source_url="https://example.invalid"))
        record = v.Store(self.root).get("test")
        self.assertEqual(record["source"], "manual")
        self.assertEqual(record["source_url"], "https://vndb.org/v15")
        self.assertTrue(record["updated_at"])
        self.assertNotIn("description", record)
        record["image"]["id"] = "fake"
        self.assertEqual(self.store.get("test")["image"], SAFE)
        self.store.set("test", None)
        self.assertEqual(v.Store(self.root).items(), {})

    def test_concurrent_associations_are_not_lost(self):
        stores = [self.store, v.Store(self.root)]
        with ThreadPoolExecutor(max_workers=6) as threads:
            list(threads.map(lambda i: stores[i % 2].set(f"g{i}", ENTRY), range(24)))
        self.assertEqual(len(stores[0].items()), 24)
        self.assertEqual(len(stores[1].items()), 24)
        self.assertEqual(len(v.Store(self.root).items()), 24)

    def test_atomic_write_failure_and_corrupt_json_preserve_original(self):
        self.store.set("first", ENTRY)
        before = self.store.path.read_bytes()
        with patch.object(v.os, "replace", side_effect=OSError("read only")):
            with self.assertRaises(OSError):
                self.store.set("second", ENTRY)
        self.assertEqual(self.store.path.read_bytes(), before)
        self.assertIsNone(self.store.get("second"))
        self.assertFalse(list(self.store.root.glob("*.tmp")))
        self.store.path.write_bytes(b"broken")
        with self.assertRaises(v.VNDBError):
            self.store.set("second", ENTRY)
        self.assertEqual(self.store.path.read_bytes(), b"broken")

    def test_cover_is_keyed_by_verified_image_not_title_or_game_path(self):
        raw = jpeg()
        path = self.store.save_cover(dict(ENTRY, title="../anything"), raw)
        self.assertEqual(path, self.root / "vndb/covers/cv123.jpg")
        self.assertEqual(v.Store(self.root).cover(ENTRY), path)
        self.assertIsNone(self.store.cover(dict(ENTRY, image=dict(SAFE, violence=1))))
        with self.assertRaises(v.VNDBError):
            self.store.save_cover(dict(ENTRY, image=dict(SAFE, id="../cv123")), raw)
        with self.assertRaises(v.VNDBError):
            self.store.save_cover(ENTRY, b"truncated")
        self.assertEqual(path.read_bytes(), raw)
        path.write_bytes(b"not jpeg")
        self.assertIsNone(self.store.cover(ENTRY))
