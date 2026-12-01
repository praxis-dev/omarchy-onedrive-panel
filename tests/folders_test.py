import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import folders


class FoldersTest(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self.tmp.cleanup)
    self.old = os.environ.get("XDG_CONFIG_HOME")
    os.environ["XDG_CONFIG_HOME"] = self.tmp.name
    self.addCleanup(self.restore_env)
    self.sync_list = Path(self.tmp.name) / "onedrive" / "sync_list"
    self.restarts = 0
    self.removals = []

  def restore_env(self):
    if self.old is None:
      os.environ.pop("XDG_CONFIG_HOME", None)
    else:
      os.environ["XDG_CONFIG_HOME"] = self.old

  def remove(self, old, new, since):
    self.removals.append((old, new))
    return 3, True

  def restart(self, ok=True):
    def run():
      self.restarts += 1
      return ok
    return run

  def test_clean_folder(self):
    for good in ("Docs", "Документы/Trades", "Camera Roll", "a/b/c", "-dash", "!bang", "#hash"):
      self.assertEqual(folders.clean_folder(good), good)
    for bad in ("", "/abs", "a/../b", "..", "a//b", "a/", "star*", "q?", "br[ack]et", "cur{ly}",
                "back\\slash", "new\nline", " lead", "trail ", "a/ b", "x" * 300,
                "/".join("d" * 9), None, 7, ["a"]):
      self.assertIsNone(folders.clean_folder(bad), bad)

  def test_parse_sync_list(self):
    text = folders.render_sync_list(["Docs", "Pics/Camera Roll"])
    self.assertEqual(folders.parse_sync_list(text), (["Docs", "Pics/Camera Roll"], [], False))
    self.assertEqual(folders.parse_sync_list("# only a comment\n\n"), ([], [], False))
    for custom in ("Docs\n", "!/Secret/*\n", "/Docs\n", "/Work/Project*/*\n", "/a/../b/*\n",
                   folders.HEADER + "\n/star*.txt\n", folders.HEADER + "\nDocs/a.txt\n"):
      self.assertEqual(folders.parse_sync_list(custom), ([], [], True), custom)
    # Single files are read back only from a list the panel wrote itself.
    text = folders.render_sync_list(["Docs"], ["Pics/cat.jpg", "top.txt"])
    self.assertEqual(text, folders.HEADER + "\n/Docs/*\n/Pics/cat.jpg\n/top.txt\n")
    self.assertEqual(folders.parse_sync_list(text), (["Docs"], ["Pics/cat.jpg", "top.txt"], False))

  def test_normalize_files(self):
    self.assertEqual(folders.normalize_files(["b.txt", "Docs/a.txt", "Pics/x.jpg", "b.txt"], ["Docs"]), ["Pics/x.jpg", "b.txt"])
    self.assertEqual(folders.normalize_files(None, ["Docs"]), [])
    for bad in (["../x"], ["a*"], ["Docs"], "a.txt", ["x"] * 501):
      self.assertIsNone(folders.normalize_files(bad, ["Docs"]), bad)
    deep = "/".join("d" * 8) + "/f.txt"
    self.assertEqual(folders.clean_file(deep), deep)
    self.assertIsNone(folders.clean_file(deep + "/g"))

  def test_normalize(self):
    self.assertEqual(folders.normalize(["b", "a/x", "a", "a/x/y", "b"]), ["a", "b"])
    self.assertEqual(folders.normalize(["ab", "a"]), ["a", "ab"])
    self.assertIsNone(folders.normalize(["ok", "../etc"]))
    self.assertIsNone(folders.normalize("Docs"))
    self.assertIsNone(folders.normalize(["x"] * 501))

  def test_apply_round_trip(self):
    self.assertEqual(folders.selection(), (True, [], [], False))
    result = folders.apply({"all": False, "folders": ["Docs/Work", "Docs", "Pics"]}, self.restart(), self.remove)
    self.assertEqual(result, {"ok": True, "changed": True, "removed": 3, "leftover": False})
    self.assertEqual(self.removals, [((True, [], []), (False, ["Docs", "Pics"], []))])
    self.assertEqual(self.sync_list.read_text(), folders.HEADER + "\n/Docs/*\n/Pics/*\n")
    self.assertEqual(folders.selection(), (False, ["Docs", "Pics"], [], False))
    # A file under a listed folder is already covered; one elsewhere gets its own rule.
    request = {"all": False, "folders": ["Docs", "Pics"], "files": ["Docs/a.txt", "Other/b.txt"]}
    self.assertEqual(folders.apply(request, self.restart(), self.remove)["changed"], True)
    self.assertEqual(self.sync_list.read_text(), folders.HEADER + "\n/Docs/*\n/Pics/*\n/Other/b.txt\n")
    self.assertEqual(folders.selection(), (False, ["Docs", "Pics"], ["Other/b.txt"], False))
    self.assertEqual(folders.apply({"all": False, "folders": ["Docs", "Pics"]}, self.restart(), self.remove)["changed"], True)
    self.assertEqual(self.removals[-1], ((False, ["Docs", "Pics"], ["Other/b.txt"]), (False, ["Docs", "Pics"], [])))
    self.restarts = 1
    # The same selection again does nothing, and does not restart the client.
    self.assertEqual(folders.apply({"all": False, "folders": ["Pics", "Docs"]}, self.restart(), self.remove),
                     {"ok": True, "changed": False})
    self.assertEqual(self.restarts, 1)
    # Back to everything removes the file but keeps a backup of it.
    self.assertEqual(folders.apply({"all": True}, self.restart(), self.remove)["changed"], True)
    self.assertFalse(self.sync_list.exists())
    self.assertGreaterEqual(len(list(self.sync_list.parent.glob("sync_list.bak.*"))), 1)

  def test_apply_refusals(self):
    for request in (None, [], {"all": False}, {"all": False, "folders": []},
                    {"all": False, "folders": ["../x"]}, {"all": "yes", "folders": ["a*"]},
                    {"all": False, "folders": ["a"], "files": ["../x"]}, {"all": False, "files": []}):
      self.assertFalse(folders.apply(request, self.restart(), self.remove)["ok"], request)
    self.assertEqual(self.restarts, 0)
    self.assertFalse(self.sync_list.exists())

  def test_hand_written_sync_list_is_left_alone(self):
    self.sync_list.parent.mkdir(parents=True)
    self.sync_list.write_text("!/Secret/*\n/Work\n")
    self.assertEqual(folders.selection(), (False, [], [], True))
    self.assertEqual(folders.apply({"all": True}, self.restart(), self.remove)["error"], "custom-sync-list")
    self.assertEqual(self.sync_list.read_text(), "!/Secret/*\n/Work\n")
    self.assertEqual(self.restarts, 0)

  def test_failed_restart_restores_the_selection(self):
    folders.apply({"all": False, "folders": ["Docs"]}, self.restart(), self.remove)
    saved = folders.status.run
    folders.status.run = lambda command, timeout=5: (0, "")
    try:
      result = folders.apply({"all": False, "folders": ["Pics"]}, self.restart(ok=False), self.remove)
    finally:
      folders.status.run = saved
    self.assertEqual(result["error"], "restart-failed")
    self.assertEqual(folders.selection(), (False, ["Docs"], [], False))

  def tree(self):
    root = Path(self.tmp.name) / "sync"
    for name in ("Docs/Work/a.txt", "Docs/Home/b.txt", "Docs/top.txt", "Pics/Cats/c.jpg", "Pics/d.jpg", "Mine/e.txt", "loose.txt"):
      (root / name).parent.mkdir(parents=True, exist_ok=True)
      (root / name).write_text("x")
    os.symlink("/etc", root / "Docs" / "link")
    return str(root)

  def test_unticked_paths(self):
    root = self.tree()
    everything = (True, [], [])
    # Nothing goes when everything is kept, or when nothing changed.
    self.assertEqual(folders.unticked_paths(root, (False, ["Docs"], []), everything), [])
    self.assertEqual(folders.unticked_paths(root, (False, ["Docs"], []), (False, ["Docs"], [])), [])
    # A whole folder goes as one; what was never ticked is left alone.
    self.assertEqual(folders.unticked_paths(root, (False, ["Docs", "Pics"], []), (False, ["Docs"], [])), ["Pics"])
    # Narrowing a folder to a part of it takes its other contents, links as links.
    self.assertEqual(folders.unticked_paths(root, (False, ["Docs"], []), (False, ["Docs/Work"], ["Docs/top.txt"])),
                     ["Docs/Home", "Docs/link"])
    # From everything to a list: all that is not listed.
    self.assertEqual(folders.unticked_paths(root, everything, (False, ["Docs", "Pics/Cats"], ["loose.txt"])),
                     ["Mine", "Pics/d.jpg"])
    # A single file that was ticked on its own.
    self.assertEqual(folders.unticked_paths(root, (False, ["Docs"], ["Pics/Cats/c.jpg", "Pics/d.jpg"]), (False, ["Docs"], ["Pics/d.jpg"])),
                     ["Pics/Cats/c.jpg"])

  def test_remove_unticked(self):
    root = self.tree()
    old, new = (False, ["Docs"], ["Pics/Cats/c.jpg"]), (False, ["Docs"], [])
    moved = []

    def trash(paths):
      moved.extend(paths)
      for path in paths:
        os.remove(path)
      return True

    # Not before the client has dropped its record of what was synced.
    self.assertEqual(folders.remove_unticked(old, new, 0, started=lambda since: False, trash=trash, root=root), (0, False))
    self.assertEqual(moved, [])
    self.assertEqual(folders.remove_unticked(old, new, 0, started=lambda since: True, trash=lambda paths: False, root=root), (0, False))
    self.assertEqual(folders.remove_unticked(old, new, 0, started=lambda since: True, trash=trash, root=root), (1, True))
    self.assertEqual(moved, [os.path.join(root, "Pics/Cats/c.jpg")])
    # The folder that only led to it is gone; its neighbour with a file is not.
    self.assertFalse(os.path.exists(os.path.join(root, "Pics/Cats")))
    self.assertTrue(os.path.exists(os.path.join(root, "Pics/d.jpg")))
    # Nothing to move needs no waiting, and odd roots are refused.
    self.assertEqual(folders.remove_unticked(new, new, 0, started=lambda since: False, trash=trash, root=root), (0, True))
    self.assertEqual(folders.remove_unticked(old, new, 0, started=lambda since: True, trash=trash, root="/"), (0, False))

  def test_list_folders(self):
    found = [("Docs", False, 0, True), ("empty", False, 0, False), ("star*name", False, 0, True),
             ("a.txt", True, 12, False), ("q?.txt", True, 3, False)]
    asked = []

    def children(parent):
      asked.append(parent)
      return found

    rows, more = folders.list_folders("", children)
    self.assertEqual(more, 0)
    self.assertEqual([r["name"] for r in rows], ["Docs", "empty", "star*name", "a.txt", "q?.txt"])
    self.assertEqual([r["file"] for r in rows], [False, False, False, True, True])
    self.assertEqual([r["hasChildren"] for r in rows], [True, False, True, False, False])
    self.assertEqual([r["selectable"] for r in rows], [True, True, False, True, False])
    self.assertEqual(rows[3]["size"], 12)
    self.assertEqual(folders.list_folders("Docs", children)[0][0]["path"], "Docs/Docs")
    self.assertEqual(asked, ["", "Docs"])
    many = [("f%04d" % i, True, 1, False) for i in range(folders.MAX_ROWS + 40)]
    rows, more = folders.list_folders("", lambda parent: many)
    self.assertEqual((len(rows), more), (folders.MAX_ROWS, 40))


class CloudTest(unittest.TestCase):
  def setUp(self):
    self.tmp = tempfile.TemporaryDirectory()
    self.addCleanup(self.tmp.cleanup)
    self.saved = {name: os.environ.get(name) for name in ("XDG_CONFIG_HOME", "XDG_RUNTIME_DIR")}
    self.addCleanup(self.restore_env)
    os.environ["XDG_CONFIG_HOME"] = self.tmp.name
    os.environ["XDG_RUNTIME_DIR"] = str(Path(self.tmp.name) / "run")
    (Path(self.tmp.name) / "run").mkdir()
    self.config = Path(self.tmp.name) / "onedrive"
    self.config.mkdir()
    self.calls = []

  def restore_env(self):
    for name, value in self.saved.items():
      if value is None:
        os.environ.pop(name, None)
      else:
        os.environ[name] = value

  def fetch(self, pages):
    pages = list(pages)

    def run(url, data=None, headers=None):
      self.calls.append((url, data, headers))
      if data is not None:
        return {"access_token": "ACCESS", "expires_in": 3600, "refresh_token": "ROTATED"}
      return pages.pop(0)
    return run

  def test_entries(self):
    items = [
      {"name": "b.txt", "file": {}, "size": 5},
      {"name": "Zed", "folder": {"childCount": 0}},
      {"name": "alpha", "folder": {"childCount": 3}, "size": 99},
      {"name": "Notebook", "package": {"type": "oneNote"}, "folder": {"childCount": 1}},
      {"name": "Shared", "remoteItem": {"folder": {}, "size": 40, "webUrl": "https://example.invalid/s"}},
      {"name": "Vault", "remoteItem": {"folder": {}, "id": "x"}},
      {"name": "a/b", "file": {}}, {"name": "", "file": {}}, {"name": 7, "file": {}}, {"name": "odd"}, None, "junk",
      {"name": "A.txt", "file": {}, "size": True},
    ]
    self.assertEqual(folders.cloud.entries(items), [
      ("alpha", False, 99, True), ("Shared", False, 40, True), ("Zed", False, 0, False),
      ("A.txt", True, 0, False), ("b.txt", True, 5, False),
    ])

  def test_signed_out_without_a_refresh_token(self):
    with self.assertRaises(folders.cloud.CloudError) as raised:
      folders.cloud.list_children("", self.fetch([]))
    self.assertEqual(raised.exception.code, "signed-out")
    self.assertEqual(self.calls, [])

  def test_lists_pages_and_keeps_the_token_private(self):
    (self.config / "refresh_token").write_text("REFRESH\n")
    pages = [
      {"value": [{"name": "Docs", "folder": {"childCount": 1}}], "@odata.nextLink": folders.cloud.GRAPH + "/next"},
      {"value": [{"name": "a.txt", "file": {}, "size": 2}], "@odata.nextLink": "https://elsewhere.example/steal"},
    ]
    found = folders.cloud.list_children("Pics/Camera Roll", self.fetch(pages))
    self.assertEqual(found, [("Docs", False, 0, True), ("a.txt", True, 2, False)])
    urls = [call[0] for call in self.calls]
    self.assertEqual(len(urls), 3)
    self.assertTrue(urls[0].startswith("https://login.microsoftonline.com/common/"))
    self.assertIn("/me/drive/root:/Pics/Camera%20Roll:/children", urls[1])
    self.assertEqual(urls[2], folders.cloud.GRAPH + "/next")
    self.assertEqual(self.calls[1][2], {"Authorization": "Bearer ACCESS"})
    # The refresh token on disk is untouched, and the cache holds neither refresh token.
    self.assertEqual((self.config / "refresh_token").read_text(), "REFRESH\n")
    cache = folders.cloud.token_cache()
    self.assertEqual(cache.stat().st_mode & 0o777, 0o600)
    self.assertNotIn("REFRESH", cache.read_text())
    self.assertNotIn("ROTATED", cache.read_text())
    # The next listing reuses the cached access token.
    self.calls = []
    folders.cloud.list_children("", self.fetch([{"value": []}]))
    self.assertEqual([call[1] for call in self.calls], [None])
    self.assertIn("/me/drive/root/children", self.calls[0][0])

  def test_config_decides_where_to_ask(self):
    (self.config / "refresh_token").write_text("REFRESH")
    (self.config / "config").write_text('drive_id = "b!abc-123"\napplication_id = "my-app"\n# azure_ad_endpoint = "DE"\n')
    folders.cloud.list_children("", self.fetch([{"value": []}]))
    self.assertIn(b"client_id=my-app", self.calls[0][1])
    self.assertIn("/drives/b!abc-123/root/children", self.calls[1][0])
    (self.config / "config").write_text('azure_ad_endpoint = "DE"\n')
    with self.assertRaises(folders.cloud.CloudError) as raised:
      folders.cloud.list_children("", self.fetch([]))
    self.assertEqual(raised.exception.code, "unsupported")
    (self.config / "config").write_text('drive_id = "../../me"\n')
    with self.assertRaises(folders.cloud.CloudError):
      folders.cloud.list_children("", self.fetch([]))


if __name__ == "__main__":
  unittest.main()
