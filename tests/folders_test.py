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

  def restore_env(self):
    if self.old is None:
      os.environ.pop("XDG_CONFIG_HOME", None)
    else:
      os.environ["XDG_CONFIG_HOME"] = self.old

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
    self.assertEqual(folders.parse_sync_list(text), (["Docs", "Pics/Camera Roll"], False))
    self.assertEqual(folders.parse_sync_list("# only a comment\n\n"), ([], False))
    for custom in ("Docs\n", "!/Secret/*\n", "/Docs\n", "/Work/Project*/*\n", "/a/../b/*\n"):
      self.assertEqual(folders.parse_sync_list(custom), ([], True), custom)

  def test_normalize(self):
    self.assertEqual(folders.normalize(["b", "a/x", "a", "a/x/y", "b"]), ["a", "b"])
    self.assertEqual(folders.normalize(["ab", "a"]), ["a", "ab"])
    self.assertIsNone(folders.normalize(["ok", "../etc"]))
    self.assertIsNone(folders.normalize("Docs"))
    self.assertIsNone(folders.normalize(["x"] * 501))

  def test_apply_round_trip(self):
    self.assertEqual(folders.selection(), (True, [], False))
    result = folders.apply({"all": False, "folders": ["Docs/Work", "Docs", "Pics"]}, self.restart())
    self.assertEqual(result, {"ok": True, "changed": True})
    self.assertEqual(self.sync_list.read_text(), folders.HEADER + "\n/Docs/*\n/Pics/*\n")
    self.assertEqual(folders.selection(), (False, ["Docs", "Pics"], False))
    # The same selection again does nothing, and does not restart the client.
    self.assertEqual(folders.apply({"all": False, "folders": ["Pics", "Docs"]}, self.restart()),
                     {"ok": True, "changed": False})
    self.assertEqual(self.restarts, 1)
    # Back to everything removes the file but keeps a backup of it.
    self.assertEqual(folders.apply({"all": True}, self.restart()), {"ok": True, "changed": True})
    self.assertFalse(self.sync_list.exists())
    self.assertEqual(len(list(self.sync_list.parent.glob("sync_list.bak.*"))), 1)

  def test_apply_refusals(self):
    for request in (None, [], {"all": False}, {"all": False, "folders": []},
                    {"all": False, "folders": ["../x"]}, {"all": "yes", "folders": ["a*"]}):
      self.assertFalse(folders.apply(request, self.restart())["ok"], request)
    self.assertEqual(self.restarts, 0)
    self.assertFalse(self.sync_list.exists())

  def test_hand_written_sync_list_is_left_alone(self):
    self.sync_list.parent.mkdir(parents=True)
    self.sync_list.write_text("!/Secret/*\n/Work\n")
    self.assertEqual(folders.selection(), (False, [], True))
    self.assertEqual(folders.apply({"all": True}, self.restart())["error"], "custom-sync-list")
    self.assertEqual(self.sync_list.read_text(), "!/Secret/*\n/Work\n")
    self.assertEqual(self.restarts, 0)

  def test_failed_restart_restores_the_selection(self):
    folders.apply({"all": False, "folders": ["Docs"]}, self.restart())
    saved = folders.status.run
    folders.status.run = lambda command, timeout=5: (0, "")
    try:
      result = folders.apply({"all": False, "folders": ["Pics"]}, self.restart(ok=False))
    finally:
      folders.status.run = saved
    self.assertEqual(result["error"], "restart-failed")
    self.assertEqual(folders.selection(), (False, ["Docs"], False))

  def test_list_folders(self):
    root = Path(self.tmp.name) / "sync"
    (root / "Docs" / "Work").mkdir(parents=True)
    (root / "empty").mkdir()
    (root / "star*name").mkdir()
    (root / "file.txt").write_text("x")
    os.symlink("/etc", root / "link")
    rows = folders.list_folders(str(root), "")
    self.assertEqual([r["name"] for r in rows], ["Docs", "empty", "star*name"])
    self.assertEqual([r["hasChildren"] for r in rows], [True, False, False])
    self.assertEqual([r["selectable"] for r in rows], [True, True, False])
    self.assertEqual(folders.list_folders(str(root), "Docs")[0]["path"], "Docs/Work")
    self.assertEqual(folders.list_folders(str(root), "missing"), [])


if __name__ == "__main__":
  unittest.main()
