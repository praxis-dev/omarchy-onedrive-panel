import json
import os
import tempfile
import sys
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import status


def journal(*rows):
  return "\n".join(json.dumps({"MESSAGE": m, "__REALTIME_TIMESTAMP": str(ts * 1_000_000)}) for ts, m in rows)


class StatusTest(unittest.TestCase):
  def test_activity_parsing(self):
    entries = status.parse_journal(journal(
      (10, "Downloading file: ./Docs/a.txt ... done"),
      (11, "Uploading new file: b.txt ... failed!"),
      (12, "Uploading modified file: Docs/c d.txt ... done"),
      (13, "Deleting local file: old.txt"),
      (14, "Deleting item from Microsoft OneDrive: Docs/gone"),
      (15, "Something unrelated"),
    ) + "\nnot json\n" + json.dumps({"MESSAGE": [1, 2], "__REALTIME_TIMESTAMP": "5"}))
    rows = status.parse_activity(entries, "/home/u/OneDrive", 25)
    self.assertEqual([r["name"] for r in rows], ["gone", "old.txt", "c d.txt", "b.txt", "a.txt"])
    self.assertEqual(rows[-1]["path"], "/home/u/OneDrive/Docs/a.txt")
    self.assertEqual(rows[-1]["folder"], "Docs")
    self.assertFalse(rows[3]["ok"])
    self.assertEqual(rows[0]["action"], "delete")
    self.assertEqual(len(status.parse_activity(entries, "/o", 2)), 2)

  def test_hostile_paths_are_dropped_or_kept_inside(self):
    markup = '<img src=x onerror=y>'
    entries = status.parse_journal(journal(
      (1, "Downloading file: ../../etc/passwd ... done"),
      (2, "Downloading file: /etc/shadow ... done"),
      (3, "Downloading file: a//b ... done"),
      (4, "Downloading file: " + "x" * 5000 + " ... done"),
      (5, "Downloading file: ok\x1b[31m.txt ... done"),
      (6, "Downloading file: " + markup + ".txt ... done"),
    ))
    rows = status.parse_activity(entries, "/o", 25)
    self.assertEqual(len(rows), 2)
    self.assertEqual(rows[1]["name"], "ok[31m.txt")
    for row in rows:
      self.assertTrue(row["path"].startswith("/o/"))
      self.assertNotIn("..", row["path"].split("/"))

  def test_parse_total(self):
    line = lambda m, c: json.dumps({"MESSAGE": m, "__CURSOR": c})
    prefix = "Number of items to download from Microsoft OneDrive: "
    self.assertEqual(status.parse_total(line(prefix + "30635", "s=abc")), (30635, "s=abc"))
    self.assertEqual(status.parse_total(line(prefix + "12 <b>", "s=abc")), (0, ""))
    self.assertEqual(status.parse_total(line(prefix + "7", "")), (0, ""))
    self.assertEqual(status.parse_total("not json\n" + json.dumps({"MESSAGE": [1]})), (0, ""))
    self.assertEqual(status.parse_total(line(prefix + "9" * 30, "s=x"))[0], status.MAX_TOTAL)

  def test_parse_quota(self):
    out = "Remaining: 569.60 GB (611603342950 bytes)\nTotal:     1029.00 GB (1104880336896 bytes)\nUsed:      459.40 GB (493276993946 bytes)\n"
    self.assertEqual(status.parse_quota(out), 493276993946)
    self.assertEqual(status.parse_quota("Used: <b>lots</b>"), 0)
    self.assertEqual(status.parse_quota(""), 0)
    self.assertEqual(status.parse_quota("Used: x (%s bytes)" % ("9" * 40)), status.MAX_BYTES)

  def test_local_bytes(self):
    import os, tempfile
    with tempfile.TemporaryDirectory() as root:
      os.makedirs(os.path.join(root, "a", "b"))
      for rel, size in (("x", 10), ("a/y", 20), ("a/b/z", 30)):
        with open(os.path.join(root, rel), "wb") as f:
          f.write(b"0" * size)
      os.symlink("/etc", os.path.join(root, "link"))
      self.assertEqual(status.local_bytes(root), 60)
      self.assertEqual(status.local_bytes(root, budget=-1), 0)
      self.assertEqual(status.local_bytes(os.path.join(root, "missing")), 0)

  def test_estimate(self):
    # Too little history: no estimate, first sample recorded.
    eta, s = status.estimate([], "bytes", 100, 1000, 1000)
    self.assertEqual((eta, s), (0, [[1000, 100]]))
    # 100 bytes in 100 s -> 800 left takes 800 s.
    eta, s = status.estimate(s, "bytes", 200, 1000, 1100)
    self.assertEqual(eta, 800)
    self.assertEqual(len(s), 2)
    # Polls closer together than the sampling interval are not stored.
    self.assertEqual(len(status.estimate(s, "bytes", 205, 1000, 1105)[1]), 2)
    # A long pause, or progress going backwards, starts the history over.
    self.assertEqual(status.estimate(s, "bytes", 300, 1000, 1100 + status.RATE_MAX_GAP + 1), (0, [[1401, 300]]))
    self.assertEqual(status.estimate(s, "bytes", 50, 1000, 1200), (0, [[1200, 50]]))
    # Old samples leave the window; junk is ignored; no progress means no estimate.
    eta, s2 = status.estimate([[0, 0], "junk", [None]], "bytes", 10, 1000, status.RATE_WINDOW + 500)
    self.assertEqual(s2, [[status.RATE_WINDOW + 500, 10]])
    self.assertEqual(status.estimate([[1000, 100]], "bytes", 100, 1000, 1200)[0], 0)
    self.assertEqual(status.estimate([[1000, 100]], "bytes", 1000, 1000, 1200)[0], 0)
    # Absurdly slow rates give no estimate rather than a silly one.
    self.assertEqual(status.estimate([[1000, 0]], "bytes", 1, 10 ** 14, 1100)[0], 0)

  def test_parse_pending(self):
    self.assertEqual(status.parse_pending("  Approximate download data:    30.28 GB (32517055809 bytes)\n"), 32517055809)
    self.assertEqual(status.parse_pending("  Approximate download data:    512 bytes\n"), 512)
    self.assertEqual(status.parse_pending("Microsoft OneDrive -> Local filesystem\n  No pending remote changes detected.\n"), 0)
    self.assertEqual(status.parse_pending("Approximate upload data: 1 KB (1024 bytes)"), -1)
    self.assertEqual(status.parse_pending("<b>Approximate download data: lots</b>"), -1)

  def test_scope_counts_listed_folders_and_single_files(self):
    with tempfile.TemporaryDirectory() as tmp:
      saved = os.environ.get("XDG_CONFIG_HOME")
      os.environ["XDG_CONFIG_HOME"] = tmp
      try:
        root = os.path.join(tmp, "sync")
        os.makedirs(os.path.join(root, "Docs"))
        os.makedirs(os.path.join(root, "Pics"))
        os.makedirs(os.path.join(tmp, "onedrive"))
        for name, size in (("Docs/a.txt", 10), ("Pics/cat.jpg", 7), ("Pics/dog.jpg", 500)):
          with open(os.path.join(root, name), "wb") as handle:
            handle.write(b"x" * size)
        with open(os.path.join(tmp, "onedrive", "sync_list"), "w") as handle:
          handle.write("# header\n/Docs/*\n/Pics/cat.jpg\n/Pics/missing.jpg\n")
        self.assertEqual(status.scope_bytes(root), 17)
      finally:
        if saved is None:
          os.environ.pop("XDG_CONFIG_HOME", None)
        else:
          os.environ["XDG_CONFIG_HOME"] = saved

  def test_filtered(self):
    self.assertFalse(status.filtered(""))
    self.assertFalse(status.filtered("# just a comment\n\n   \n"))
    self.assertTrue(status.filtered("# header\n/Docs/*\n"))

  def test_build_steps(self):
    S = status
    states = lambda steps: [(s["key"], s["state"]) for s in steps]
    self.assertEqual(S.build_steps([], 100, False, 0, 0), [])
    # Just started: nothing heard from the client yet.
    self.assertEqual(states(S.build_steps([], 100, True, 0, 0)),
                     [("start", "done"), ("connect", "active"), ("list", "todo"), ("download", "todo"), ("watch", "todo")])
    e = [(90, S.SYNC_DONE), (105, S.CONNECTED), (106, S.RESYNC), (110, S.SYNC_START)]
    steps = S.build_steps(e, 100, True, 0, 0, expected_listing=780)
    self.assertEqual(states(steps)[1:4], [("connect", "done"), ("list", "active"), ("download", "todo")])
    self.assertEqual((steps[2]["startTs"], steps[2]["total"], steps[2]["resync"]), (110, 780, True))
    e += [(890, "Processed 32353 applicable JSON items received from Microsoft OneDrive"),
          (891, "Number of items to download from Microsoft OneDrive: 340")]
    steps = S.build_steps(e, 100, True, 12, 340)
    self.assertEqual(states(steps)[2:], [("list", "done"), ("download", "active"), ("watch", "todo")])
    self.assertEqual((steps[2]["endTs"], steps[2]["count"]), (890, 32353))
    self.assertEqual((steps[3]["count"], steps[3]["total"]), (12, 340))
    e.append((2000, S.SYNC_DONE))
    steps = S.build_steps(e, 100, True, 340, 340)
    self.assertEqual(states(steps)[3:], [("download", "done"), ("watch", "active")])
    self.assertEqual(steps[3]["count"], 340)
    # A later pass with nothing to move: just the check and the watch.
    e += [(2300, S.SYNC_START), (2310, S.SYNC_DONE)]
    steps = S.build_steps(e, 100, True, 0, 0)
    self.assertEqual(states(steps), [("list", "done"), ("watch", "active")])
    self.assertEqual((steps[0]["routine"], steps[0]["resync"], steps[0]["endTs"]), (True, False, 2310))

  def test_build_steps_routine_pass(self):
    S = status
    states = lambda steps: [(s["key"], s["state"]) for s in steps]
    first = [(105, S.CONNECTED), (110, S.SYNC_START), (120, S.SYNC_DONE)]
    # An hourly full check in progress, with the time the last listing took.
    e = first + [(400, S.CONNECTED), (401, S.SYNC_START), (402, S.FULL_SCAN + " to ensure consistent local state")]
    steps = S.build_steps(e, 100, True, 0, 0, expected_listing=300)
    self.assertEqual(states(steps), [("list", "active"), ("watch", "todo")])
    self.assertEqual((steps[0]["full"], steps[0]["total"], steps[0]["startTs"]), (True, 300, 401))
    # It finds a local file and uploads it.
    e += [(700, "Processed 1510 applicable JSON items received from Microsoft OneDrive"),
          (705, "New items to upload to Microsoft OneDrive: 2"),
          (710, "Uploading new file: ./a/one.pdf ... done")]
    steps = S.build_steps(e, 100, True, 0, 0)
    self.assertEqual(states(steps), [("list", "done"), ("upload", "active"), ("watch", "todo")])
    self.assertEqual((steps[0]["endTs"], steps[1]["count"], steps[1]["total"]), (700, 1, 2))
    e += [(712, "Uploading new file: ./a/two.pdf ... failed!"),
          (715, "Processed 3 applicable JSON items received from Microsoft OneDrive"), (716, S.SYNC_DONE)]
    steps = S.build_steps(e, 100, True, 0, 0)
    self.assertEqual(states(steps), [("list", "done"), ("upload", "done"), ("watch", "active")])
    self.assertEqual((steps[0]["count"], steps[1]["endTs"], steps[2]["startTs"]), (1510, 712, 716))
    # A quick pass that downloads something.
    e += [(1000, S.SYNC_START), (1002, "Number of items to download from Microsoft OneDrive: 4")]
    steps = S.build_steps(e, 100, True, 1, 4)
    self.assertEqual(states(steps), [("list", "done"), ("download", "active"), ("watch", "todo")])
    self.assertEqual((steps[1]["count"], steps[1]["total"]), (1, 4))
    # A file saved while the client is idle is uploaded without a new pass.
    e = first + [(500, "Uploading modified file: ./a/one.pdf ... done")]
    steps = S.build_steps(e, 100, True, 0, 0)
    self.assertEqual(states(steps)[-2:], [("upload", "done"), ("watch", "active")])

  def test_summarize(self):
    e = [(5, status.SYNC_DONE), (100, status.SYNC_START)]
    self.assertEqual(status.summarize(e, 50, False), ("stopped", 5, ""))
    self.assertEqual(status.summarize(e, 50, True)[0], "syncing")
    self.assertEqual(status.summarize([], 50, True)[0], "syncing")
    e.append((120, status.SYNC_DONE))
    self.assertEqual(status.summarize(e, 50, True), ("synced", 120, ""))
    e.append((130, "ERROR: Check your configuration"))
    state, _, error = status.summarize(e, 50, True)
    self.assertEqual(state, "error")
    self.assertIn("Check your configuration", error)
    e.append((140, status.SYNC_PARTIAL))
    self.assertEqual(status.summarize(e, 50, True)[0], "error")
    e.append((150, status.SYNC_DONE))
    self.assertEqual(status.summarize(e, 50, True), ("synced", 150, ""))

  def test_summarize_treats_a_lost_connection_as_offline(self):
    down = [(130, "Cannot connect to the Microsoft OneDrive Service - Network Connection Issue: Could not resolve hostname on handle 7F3D"),
            (130, "ERROR: Microsoft OneDrive API returned an error with the following message:"),
            (130, "Error Message:       Could not resolve hostname on handle 7F3D")]
    e = [(100, status.SYNC_START), (120, status.SYNC_DONE)] + down
    self.assertEqual(status.summarize(e, 50, True), ("offline", 120, ""))
    e.append((131, "Microsoft OneDrive service is not reachable at this time. Will re-try on next sync attempt."))
    self.assertEqual(status.summarize(e + down, 50, True), ("offline", 120, ""))
    back = e + [(140, "Successfully reached the Microsoft OneDrive Service")]
    self.assertEqual(status.summarize(back, 50, True), ("synced", 120, ""))
    self.assertEqual(status.summarize(back + [(141, status.SYNC_START)], 50, True)[0], "syncing")
    # A network failure reported only as an error is offline too.
    only = [(100, status.SYNC_START), (120, status.SYNC_DONE)] + down[1:]
    self.assertEqual(status.summarize(only, 50, True), ("offline", 120, ""))
    # A different error while offline still shows.
    self.assertEqual(status.summarize(e + [(150, "ERROR: Check your configuration")], 50, True)[0], "error")

  def test_summarize_shows_the_reason_of_an_error(self):
    e = [(100, status.SYNC_START),
         (110, "ERROR: Microsoft OneDrive API returned an error with the following message:"),
         (110, "Error Message:       HTTP request returned status code 507 on handle 7F3D480CF950")]
    self.assertEqual(status.summarize(e, 50, True), ("error", 0, "HTTP request returned status code 507"))
    # Without a reason the heading stays.
    self.assertIn("returned an error", status.summarize(e[:2], 50, True)[2])

  def test_reachable(self):
    self.assertTrue(status.reachable(resolve=lambda host, port: [("x",)]))
    self.assertFalse(status.reachable(resolve=lambda host, port: []))
    def fail(host, port):
      raise OSError("no network")
    self.assertFalse(status.reachable(resolve=fail))
    self.assertFalse(status.reachable(resolve=lambda host, port: time.sleep(1), timeout=0.05))

  def test_summarize_recovers_from_a_retried_error(self):
    curl = [(110, "ERROR: Encountered a std.net.curl.CurlException:"),
            (110, "Error Message:    Failure when receiving data from the peer on handle 7F"),
            (110, "Calling Function: onedrive.OneDriveApi.downloadById")]
    e = [(100, status.SYNC_START)] + curl
    self.assertEqual(status.summarize(e, 50, True)[0], "error")
    retried = e + [(111, "Retrying the respective Microsoft Graph API call for Internal Thread ID: x ...")]
    self.assertEqual(status.summarize(retried, 50, True), ("syncing", 0, ""))
    # A transfer that finishes afterwards clears it too; a failed one does not.
    self.assertEqual(status.summarize(e + [(112, "Downloading file: a/b.txt ... done")], 50, True)[0], "syncing")
    self.assertEqual(status.summarize(e + [(112, "Downloading file: a/b.txt ... failed!")], 50, True)[0], "error")
    # Two errors in a row still go back to the state before the first.
    self.assertEqual(status.summarize(e + curl + retried[-1:], 50, True)[0], "syncing")
    # The end-of-cycle failure summary is not undone by a retry line.
    partial = [(100, status.SYNC_START), (120, status.SYNC_PARTIAL), (121, retried[-1][1])]
    self.assertEqual(status.summarize(partial, 50, True)[0], "error")
    # After a finished cycle, a retried error leaves it synced.
    done = [(100, status.SYNC_START), (120, status.SYNC_DONE)] + [(130, m) for _, m in curl] + [(131, retried[-1][1])]
    self.assertEqual(status.summarize(done, 50, True), ("synced", 120, ""))


if __name__ == "__main__":
  unittest.main()
