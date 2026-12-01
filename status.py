"""Report the state of the onedrive sync client as one JSON object.

Reads local state: the client's config directory, its systemd user unit, and
that unit's journal. Network use is optional and goes through the client's own
read-only commands, so that progress can be measured in bytes: the drive's
used space during a first full sync, and the pending download size otherwise.
"""

import json
import os
import re
import hashlib
import shutil
import subprocess
import socket
import sys
import threading
import time
from pathlib import Path

UNIT = "onedrive.service"
JOURNAL_LINES = 800
MAX_PATH_LEN = 1024
MAX_ERROR_LEN = 200

SYNC_START = "Starting a sync with Microsoft OneDrive"
SYNC_INITIAL = "Performing initial synchronisation"
SYNC_DONE = "Sync with Microsoft OneDrive is complete"
SYNC_PARTIAL = "Sync with Microsoft OneDrive has completed, however there are items that failed to sync"
RETRYING = "Retrying the respective Microsoft Graph API call"
# A lost connection is not a sync problem: the client keeps running and tries
# again by itself, and says so when it gets through.
NETWORK_DOWN = ("Cannot connect to the Microsoft OneDrive Service", "service is not reachable",
                "service not reachable", "service has been interrupted")
NETWORK_UP = ("Successfully reached the Microsoft OneDrive Service", "service has been restored")
# The client reports an error as a heading line and the reason on the next one.
ERROR_DETAIL = "Error Message:"
HANDLE = re.compile(r"\s+on handle [0-9A-Fa-f]+\s*$")
NETWORK_ERRORS = ("Could not resolve hostname", "Timeout was reached", "Could not connect to server",
                  "Couldn't connect to server", "Couldn't resolve host")
REACH_HOST = "graph.microsoft.com"
REACH_TIMEOUT = 2

ACTIONS = (
  ("Downloading file: ", "download"),
  ("Uploading new file: ", "upload"),
  ("Uploading modified file: ", "upload"),
  ("Deleting local file: ", "delete"),
  ("Deleting local directory: ", "delete"),
  ("Deleting item from Microsoft OneDrive: ", "delete"),
)
RESULT = re.compile(r" \.\.\. (done|failed!)$")
# journalctl --grep patterns; both carry capitals, so they match case-sensitively.
TOTAL_GREP = "Number of items to download from Microsoft OneDrive: [0-9]+"
TOTAL = re.compile(r"Number of items to download from Microsoft OneDrive: (\d+)\s*$")
FINISHED_GREP = r"Downloading file: .* \.\.\. (done|failed!)$"
MAX_TOTAL = 100_000_000
MAX_BYTES = 10 ** 15
QUOTA_USED = re.compile(r"^Used:\s.*\((\d+) bytes\)\s*$", re.MULTILINE)
QUOTA_TTL = 6 * 3600
QUOTA_RETRY = 15 * 60
# Time left is the remainder over the average rate of the last half hour.
RATE_WINDOW = 30 * 60
RATE_MIN_SPAN = 60
RATE_MAX_GAP = 5 * 60
RATE_SAMPLE_EVERY = 30
MAX_ETA = 365 * 86400
CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def run(command, timeout=5):
  try:
    done = subprocess.run(command, check=False, capture_output=True, text=True, timeout=timeout)
  except (OSError, subprocess.TimeoutExpired):
    return 1, ""
  return done.returncode, done.stdout


def config_dir():
  base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
  return Path(base) / "onedrive"


def sync_dir():
  """The sync_dir from the client's config file, or its default ~/OneDrive."""
  value = "~/OneDrive"
  try:
    for line in (config_dir() / "config").read_text(encoding="utf-8", errors="replace").splitlines():
      match = re.match(r'\s*sync_dir\s*=\s*"([^"]+)"\s*$', line)
      if match:
        value = match.group(1)
  except OSError:
    pass
  return os.path.abspath(os.path.expanduser(value))


def unit_state():
  code, out = run(["systemctl", "--user", "show", UNIT, "--timestamp=unix",
                   "-p", "ActiveState", "-p", "UnitFileState", "-p", "ActiveEnterTimestamp",
                   "-p", "InactiveExitTimestamp"])
  props = {}
  if code == 0:
    for line in out.splitlines():
      key, _, value = line.partition("=")
      props[key] = value.strip()

  def stamp(name):
    try:
      return int(props.get(name, "").lstrip("@") or 0)
    except ValueError:
      return 0

  return {
    "active": props.get("ActiveState", "inactive"),
    "enabled": props.get("UnitFileState", "") == "enabled",
    # InactiveExit is when the unit left "inactive", so it covers the
    # 15 second start delay the packaged unit has before the client runs.
    "startedTs": stamp("InactiveExitTimestamp") or stamp("ActiveEnterTimestamp"),
  }


def journal_entries():
  code, out = run(["journalctl", "--user", "-u", UNIT, "-o", "json", "--no-pager",
                   "-n", str(JOURNAL_LINES)], timeout=8)
  if code != 0:
    return []
  return parse_journal(out)


def parse_journal(text):
  entries = []
  for line in text.splitlines():
    try:
      record = json.loads(line)
      message = record.get("MESSAGE")
      ts = int(record.get("__REALTIME_TIMESTAMP", 0)) // 1_000_000
    except (ValueError, TypeError, AttributeError):
      continue
    if isinstance(message, str) and ts > 0:
      entries.append((ts, message.strip()))
  return entries


def parse_total(text):
  """(total, cursor) from the journal JSON of the client's download-count line."""
  total, cursor = 0, ""
  for line in text.splitlines():
    try:
      record = json.loads(line)
      match = TOTAL.search(record.get("MESSAGE", ""))
      found = record.get("__CURSOR", "")
    except (ValueError, TypeError, AttributeError):
      continue
    if match and isinstance(found, str) and found:
      total, cursor = min(MAX_TOTAL, int(match.group(1))), found
  return total, cursor


def download_progress(started_ts):
  """(done, total) for the download batch the running client last announced.

  The client logs how many files a pass has to fetch, then one line per file.
  The journal is asked to do the matching, so a batch of tens of thousands of
  files costs a few milliseconds rather than a full read.
  """
  base = ["journalctl", "--user", "-u", UNIT, "--no-pager"]
  since = ["--since", "@%d" % started_ts] if started_ts > 0 else []
  code, out = run(base + since + ["-g", TOTAL_GREP, "-o", "json", "-n", "1"], timeout=8)
  if code != 0:
    return 0, 0
  total, cursor = parse_total(out)
  if total <= 0:
    return 0, 0
  code, out = run(base + ["--after-cursor", cursor, "-g", FINISHED_GREP, "-o", "cat"], timeout=8)
  done = out.count("\n") if code == 0 else 0  # No match exits non-zero: nothing fetched yet.
  return min(done, total), total


def initial_sync_pending():
  """True while the client says its first full sync has never completed."""
  try:
    status = json.loads((config_dir() / "monitor-status.json").read_text(encoding="utf-8"))
    return status["sync"]["initial_successful_sync_completed"] is False
  except (OSError, ValueError, KeyError, TypeError):
    return False


CONNECTED = "Successfully reached the Microsoft OneDrive Service"
RESYNC = "Deleting the saved application sync status"
PROCESSED = re.compile(r"Processed (\d+) applicable JSON items")
UPLOAD_TOTAL = re.compile(r"New items to upload to Microsoft OneDrive: (\d+)\s*$")
UPLOADED = re.compile(r"^Uploading (?:new|modified) file: .* \.\.\. (done|failed!)$")
FULL_SCAN = "Performing a full scan of online data"
MILESTONE_GREP = ("Successfully reached the Microsoft|Deleting the saved application sync|Starting a sync with Microsoft"
                  "|Processed [0-9]+ applicable JSON|Number of items to download from Microsoft"
                  "|Sync with Microsoft OneDrive (is complete|has completed)"
                  "|Performing a full scan of online data|New items to upload to Microsoft OneDrive: [0-9]+"
                  r"|Uploading (new|modified) file: .* \.\.\. (done|failed!)$")
MAX_MILESTONES = 400


def milestones(started_ts):
  """The journal lines that mark a step of the running client, oldest first."""
  command = ["journalctl", "--user", "-u", UNIT, "--no-pager", "-o", "json", "-g", MILESTONE_GREP,
             "-n", str(MAX_MILESTONES)]
  if started_ts > 0:
    command += ["--since", "@%d" % started_ts]
  code, out = run(command, timeout=8)
  # journalctl lists matches newest first when --grep is combined with --lines.
  entries = parse_journal(out) if code == 0 else []
  if len(entries) > 1 and entries[0][0] > entries[-1][0]:
    entries.reverse()
  return entries


def build_steps(entries, started_ts, running, files_done, files_total, expected_listing=0):
  """What the client has done, is doing, and has left to do, in order.

  Each step is {key, state: done|active|todo, startTs, endTs, count, total}.
  The first pass after the service starts is: start, connect, list (read the
  drive), download, watch. Every later pass is: list (check for changes),
  download and upload when there was something to move, watch.
  """
  def step(key, state="todo", start=0, end=0, count=0, total=0):
    return {"key": key, "state": state, "startTs": start, "endTs": end, "count": count, "total": total}

  if not running:
    return []
  entries = [(ts, message) for ts, message in entries if ts >= started_ts]
  connected = next((ts for ts, message in entries if CONNECTED in message), 0)
  resync = any(RESYNC in message for _, message in entries)
  begun, index, passes = 0, 0, 0
  for i, (ts, message) in enumerate(entries):
    if SYNC_START in message:
      begun, index = ts, i
    elif SYNC_DONE in message or SYNC_PARTIAL in message:
      passes += 1
  listed, items, announced, finished, full = 0, 0, 0, 0, False
  upload_total, uploaded, upload_start, upload_end = 0, 0, 0, 0
  for ts, message in entries[index:] if begun else []:
    match = PROCESSED.search(message)
    upload = UPLOAD_TOTAL.search(message)
    if match:
      # A pass reads the drive again at its end; the first read is the listing.
      if not listed:
        listed, items = ts, min(MAX_TOTAL, int(match.group(1)))
    elif TOTAL.search(message):
      announced = ts
    elif FULL_SCAN in message:
      full = True
    elif upload:
      upload_total += min(MAX_TOTAL, int(upload.group(1)))
      upload_start = upload_start or ts
    elif UPLOADED.search(message):
      uploaded += 1
      upload_start, upload_end = upload_start or ts, ts
    elif SYNC_DONE in message or SYNC_PARTIAL in message:
      finished = ts
      passes -= 1  # Passes that ended before this one began.
  upload_total = max(upload_total, uploaded)
  routine = passes > 0

  steps = []
  if not routine:
    steps.append(step("start", "done", started_ts, started_ts))
    steps.append(step("connect", "done", started_ts, connected) if connected else step("connect", "active", started_ts))

  moving = announced or upload_start
  if not begun:
    steps.append(step("list"))
  elif listed or moving or finished:
    steps.append(step("list", "done", begun, listed or moving or finished, items))
  else:
    steps.append(step("list", "active", begun, 0, 0, expected_listing if full or not routine else 0))
  steps[-1].update({"resync": resync and not routine, "routine": routine, "full": full})

  if announced:
    over = finished or upload_start
    if over:
      steps.append(step("download", "done", announced, over, files_total))
    else:
      steps.append(step("download", "active", announced, 0, files_done, files_total))
  elif not routine:
    steps.append(step("download", "done", finished, finished) if finished else step("download"))

  if upload_total > 0:
    if uploaded >= upload_total or (finished and finished >= upload_start):
      steps.append(step("upload", "done", upload_start, upload_end or finished, uploaded, upload_total))
    else:
      steps.append(step("upload", "active", upload_start, 0, uploaded, upload_total))

  steps.append(step("watch", "active", finished) if finished else step("watch"))
  return steps


def listing_seconds(steps=None):
  """How long reading the drive took last time; remembers a newly finished read."""
  path = cache_file("listing.json")
  seconds = 0
  try:
    seconds = max(0, min(86400, int(json.loads(path.read_text(encoding="utf-8"))["seconds"])))
  except (OSError, ValueError, KeyError, TypeError):
    pass
  for row in steps or []:
    took = row["endTs"] - row["startTs"]
    if row["key"] == "list" and row["state"] == "done" and row["count"] > 0 and took > 5 and took != seconds:
      try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"seconds": took}))
      except OSError:
        pass
      return took
  return seconds


def scope_folders(root):
  """The directories whose contents count as synced: the selection, or the whole sync dir."""
  try:
    text = (config_dir() / "sync_list").read_text(encoding="utf-8", errors="replace")
  except OSError:
    return [root]
  folders = []
  for line in text.splitlines():
    line = line.strip()
    if line == "" or line.startswith("#"):
      continue
    # "/Folder/*" is a folder; a bare "/Folder/file" is one file the panel listed.
    rel = clean_relative(line[1:-2] if line.endswith("/*") else line[1:]) if line.startswith("/") else None
    if rel is None:
      return [root]  # Hand-written rules: no way to tell, so measure everything.
    folders.append(os.path.join(root, rel))
  return folders or [root]


def scope_bytes(root):
  """Bytes on disk in the folders being synced; 0 if they could not be measured in time."""
  total = 0
  for folder in scope_folders(root):
    if os.path.isfile(folder):
      try:
        total += os.path.getsize(folder)
      except OSError:
        pass
    elif os.path.isdir(folder):
      size = local_bytes(folder)
      if size <= 0 and has_files(folder):
        return 0
      total += size
  return min(MAX_BYTES, total)


def has_files(folder):
  for _, _, files in os.walk(folder):
    if files:
      return True
  return False


def filtered(text):
  """True when a sync_list holds any rule, i.e. only part of the drive syncs."""
  return any(line.strip() and not line.strip().startswith("#") for line in text.splitlines())


def selective_sync():
  try:
    return filtered((config_dir() / "sync_list").read_text(encoding="utf-8", errors="replace"))
  except OSError:
    return False


def local_bytes(root, budget=3.0):
  """Bytes on disk under the sync dir, part-fetched files included.

  The client keeps its database locked while it runs, so the files themselves
  are measured. Returns 0 if the walk outlasts its time budget.
  """
  deadline = time.monotonic() + budget
  total = 0
  stack = [root]
  while stack:
    if time.monotonic() > deadline:
      return 0
    try:
      with os.scandir(stack.pop()) as entries:
        for entry in entries:
          try:
            if entry.is_dir(follow_symlinks=False):
              stack.append(entry.path)
            elif entry.is_file(follow_symlinks=False):
              total += entry.stat(follow_symlinks=False).st_size
          except OSError:
            continue
    except OSError:
      continue
  return min(MAX_BYTES, total)


def parse_quota(text):
  """Used bytes from `onedrive --display-quota`, or 0."""
  match = QUOTA_USED.search(text)
  return min(MAX_BYTES, int(match.group(1))) if match else 0


def cache_file(name):
  base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
  return Path(base) / "omarchy-onedrive-panel" / name


def quota_cache():
  return cache_file("quota.json")


def estimate(samples, unit_name, done, total, ts):
  """(etaSec, samples) from earlier (ts, done) samples plus this reading.

  Samples are dropped when they describe another run: a different unit or
  total, progress going backwards, or a pause longer than RATE_MAX_GAP.
  etaSec is 0 while there is too little history to say.
  """
  kept = []
  for row in samples if isinstance(samples, list) else []:
    try:
      t, d = int(row[0]), int(row[1])
    except (TypeError, ValueError, IndexError):
      continue
    if kept and (t <= kept[-1][0] or d < kept[-1][1] or t - kept[-1][0] > RATE_MAX_GAP):
      kept = []
    kept.append([t, d])
  if kept and (ts < kept[-1][0] or done < kept[-1][1] or ts - kept[-1][0] > RATE_MAX_GAP):
    kept = []
  kept = [row for row in kept if ts - row[0] <= RATE_WINDOW]
  if not kept or ts - kept[-1][0] >= RATE_SAMPLE_EVERY:
    kept.append([ts, done])

  eta = 0
  span, gained = ts - kept[0][0], done - kept[0][1]
  if span >= RATE_MIN_SPAN and gained > 0 and total > done:
    seconds = (total - done) * span / gained
    eta = int(seconds) if seconds <= MAX_ETA else 0
  return eta, kept


def time_left(unit_name, done, total):
  """Seconds until the sync finishes at the recent rate, remembered between polls."""
  path = cache_file("progress.json")
  samples = []
  try:
    saved = json.loads(path.read_text(encoding="utf-8"))
    if saved.get("unit") == unit_name and saved.get("total") == total:
      samples = saved.get("samples", [])
  except (OSError, ValueError, AttributeError):
    pass
  eta, samples = estimate(samples, unit_name, done, total, now())
  try:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"unit": unit_name, "total": total, "samples": samples}))
  except OSError:
    pass
  return eta


def drive_used_bytes(allow_lookup):
  """The drive's used space, cached; asks the client only when the cache is stale."""
  cache = quota_cache()
  used, ts = 0, 0
  try:
    saved = json.loads(cache.read_text(encoding="utf-8"))
    used, ts = max(0, min(MAX_BYTES, int(saved["used"]))), int(saved["ts"])
  except (OSError, ValueError, KeyError, TypeError):
    pass
  age = now() - ts
  if not allow_lookup or 0 <= age < (QUOTA_TTL if used > 0 else QUOTA_RETRY):
    return used
  code, out = run(["onedrive", "--display-quota"], timeout=30)
  fresh = parse_quota(out) if code == 0 else 0
  try:
    # A failed lookup is stamped too, so it is retried later rather than every poll.
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"used": fresh or used, "ts": now() if fresh else now() - QUOTA_TTL + QUOTA_RETRY}))
  except OSError:
    pass
  return fresh or used


PENDING_DOWNLOAD = re.compile(r"^\s*Approximate download data:\s+(?:.*\((\d+) bytes\)|(\d+) bytes)\s*$", re.MULTILINE)
NOTHING_PENDING = "No pending remote changes detected"
ESTIMATE_RETRY = 45 * 60
ESTIMATE_TIMEOUT = 40 * 60


def parse_pending(text):
  """Bytes still to download per `onedrive --display-sync-status`, or -1 if it does not say."""
  match = PENDING_DOWNLOAD.search(text)
  if match:
    return min(MAX_BYTES, int(match.group(1) or match.group(2)))
  return 0 if NOTHING_PENDING in text else -1


def estimate_key(batch_ts):
  """Names one download batch of one folder selection."""
  try:
    rules = (config_dir() / "sync_list").read_bytes()
  except OSError:
    rules = b""
  return "%s-%d" % (hashlib.sha256(rules).hexdigest()[:16], batch_ts)


def read_estimate():
  try:
    saved = json.loads(cache_file("estimate.json").read_text(encoding="utf-8"))
    return saved if isinstance(saved, dict) else {}
  except (OSError, ValueError):
    return {}


def write_estimate(data):
  try:
    path = cache_file("estimate.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))
  except OSError:
    pass


def run_estimate(key, root):
  """Ask the client how much is left to fetch and store it. Takes many minutes.

  The command is the client's own read-only assessment; it changes no files,
  no database records and no sync cursor, and runs beside the live sync.
  """
  code, out = run(["onedrive", "--display-sync-status"], timeout=ESTIMATE_TIMEOUT)
  pending = parse_pending(out) if code == 0 else -1
  if pending < 0:
    return
  # What is on disk now plus what is still due is the size of the whole job.
  write_estimate({"key": key, "ts": now(), "total": min(MAX_BYTES, scope_bytes(root) + pending)})


def estimated_total(batch_ts, root, allow_lookup):
  """The byte size of the download batch under way, measured in the background."""
  if batch_ts <= 0:
    return 0
  key = estimate_key(batch_ts)
  saved = read_estimate()
  if saved.get("key") == key:
    try:
      if "total" in saved:
        return max(0, min(MAX_BYTES, int(saved["total"])))
      if now() - int(saved.get("ts", 0)) < ESTIMATE_RETRY:
        return 0  # Still being measured.
    except (TypeError, ValueError):
      pass
  if not allow_lookup:
    return 0
  write_estimate({"key": key, "ts": now()})
  try:
    subprocess.Popen([sys.executable, os.path.abspath(__file__), "--estimate", key, root],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)
  except OSError:
    pass
  return 0


def bytes_total(allow_lookup, batch_ts=0, root=""):
  """The size of everything due on this computer, or 0 while nothing reports it.

  A first sync of the whole drive uses the drive's used space, which is known
  at once. Anything else (a folder selection, a later pass) uses the client's
  own estimate of what is pending, which takes minutes to arrive.
  """
  if initial_sync_pending() and not selective_sync():
    return drive_used_bytes(allow_lookup)
  return estimated_total(batch_ts, root, allow_lookup)


def clean_relative(raw):
  """A log path made safe to show and to resolve under the sync dir, or None."""
  path = CONTROL.sub("", raw).strip()
  while path.startswith("./"):
    path = path[2:]
  if path == "" or len(path) > MAX_PATH_LEN or path.startswith("/"):
    return None
  if any(part in ("..", "") for part in path.split("/")):
    return None
  return path


def parse_activity(entries, root, limit):
  rows = []
  for ts, message in reversed(entries):
    for prefix, action in ACTIONS:
      index = message.find(prefix)
      if index < 0:
        continue
      rest = message[index + len(prefix):]
      result = RESULT.search(rest)
      if result:
        rest = rest[:result.start()]
      rel = clean_relative(rest)
      if rel is None:
        break
      folder = os.path.dirname(rel)
      rows.append({
        "action": action,
        "name": os.path.basename(rel),
        "folder": folder if folder else "/",
        "path": os.path.join(root, rel),
        "ts": ts,
        "ok": not (result and result.group(1) == "failed!"),
      })
      break
    if len(rows) >= limit:
      break
  return rows


def summarize(entries, started_ts, running):
  """Sync state from the journal: (state, lastSyncTs, lastError)."""
  last_sync = 0
  for ts, message in entries:
    if SYNC_DONE in message or SYNC_PARTIAL in message:
      last_sync = ts
  if not running:
    return "stopped", last_sync, ""

  state = "syncing"  # A fresh start is syncing until the journal says otherwise.
  error = ""
  before = state  # The state an error or a lost connection interrupted, to go back to on recovery.
  recoverable = False
  heading = False  # The last line was an error heading whose reason follows.
  for ts, message in entries:
    if ts < started_ts:
      continue
    detail = error_detail(message) if heading else ""
    heading = False
    if SYNC_START in message or SYNC_INITIAL in message:
      state, error, recoverable = "syncing", "", False
    elif SYNC_PARTIAL in message:
      state, error, recoverable = "error", "Some items failed to sync", False
    elif SYNC_DONE in message:
      state, error, recoverable = "synced", "", False
    elif any(mark in message for mark in NETWORK_DOWN):
      if not recoverable:
        before = state
      state, error, recoverable = "offline", "", True
    elif state == "offline" and any(mark in message for mark in NETWORK_UP):
      state, error, recoverable = before, "", False
    elif "ERROR" in message:
      heading = message.endswith(":")
      if state == "offline" and heading:
        continue  # The client's own report of the lost connection.
      if not recoverable:
        before = state
      state, recoverable = "error", True
      error = CONTROL.sub(" ", message)[:MAX_ERROR_LEN]
    elif detail:
      if state == "error" and any(mark in detail for mark in NETWORK_ERRORS):
        state, error = "offline", ""
      elif state == "error":
        error = detail[:MAX_ERROR_LEN]
    elif recoverable and (RETRYING in message or completed(message)):
      # A dropped connection is retried by the client itself; once it says so,
      # or a transfer finishes afterwards, the error is over.
      state, error, recoverable = before, "", False
      if completed(message) and state == "synced":
        state = "syncing" if ts >= now() - 20 else "synced"
    elif any(prefix in message for prefix, _ in ACTIONS) and state == "synced":
      # The client logs the start of a cycle only now and then; a transfer
      # after a finished cycle that is still fresh means it is working.
      state = "syncing" if ts >= now() - 20 else "synced"
  return state, last_sync, error


def error_detail(message):
  """The reason on the line after an error heading, without the client's internals."""
  if ERROR_DETAIL not in message:
    return ""
  return HANDLE.sub("", CONTROL.sub(" ", message.split(ERROR_DETAIL, 1)[1]).strip())


def reachable(resolve=socket.getaddrinfo, timeout=REACH_TIMEOUT):
  """True when OneDrive's host name resolves: the connection is back."""
  found = []

  def look():
    try:
      found.append(bool(resolve(REACH_HOST, 443)))
    except OSError:
      found.append(False)

  thread = threading.Thread(target=look, daemon=True)
  thread.start()
  thread.join(timeout)
  return bool(found and found[0])


def completed(message):
  """True for the client's line reporting a transfer that finished successfully."""
  return message.endswith(" ... done") and any(message.startswith(prefix) for prefix, _ in ACTIONS)


def now():
  return int(time.time())


def main():
  if len(sys.argv) == 4 and sys.argv[1] == "--estimate":
    run_estimate(sys.argv[2], sys.argv[3])
    return
  limit = 25
  if len(sys.argv) > 1:
    try:
      limit = max(1, min(100, int(sys.argv[1])))
    except ValueError:
      limit = 25
  allow_lookup = len(sys.argv) > 2 and sys.argv[2] == "quota"

  installed = shutil.which("onedrive") is not None
  token = config_dir() / "refresh_token"
  try:
    authenticated = installed and token.stat().st_size > 0
  except OSError:
    authenticated = False

  root = sync_dir()
  unit = unit_state() if installed else {"active": "inactive", "enabled": False, "startedTs": 0}
  running = unit["active"] in ("active", "activating", "reloading")

  state, last_sync, error, activity = "stopped", 0, "", []
  files_done, files_total, bytes_done, bytes_total_, eta, steps = 0, 0, 0, 0, 0, []
  if not installed:
    state = "not-installed"
  elif not authenticated:
    state = "signed-out"
  else:
    entries = journal_entries()
    state, last_sync, error = summarize(entries, unit["startedTs"], running)
    if unit["active"] == "failed":
      state, error = "error", error or "The sync service stopped with an error"
    if state == "offline" and reachable():
      state = "reconnecting"  # The network is back; the client has not tried again yet.
    activity = parse_activity(entries, root, limit)
    marks = milestones(unit["startedTs"])
    active = next((s for s in build_steps(marks, unit["startedTs"], running, 0, 0) if s["state"] == "active"), None)
    working = state == "syncing" or (state == "error" and running)
    if working and active and active["key"] == "download":
      files_done, files_total = download_progress(unit["startedTs"])
      bytes_done = scope_bytes(root)
      bytes_total_ = bytes_total(allow_lookup, active["startTs"], root) if bytes_done > 0 else 0
      bytes_done = min(bytes_done, bytes_total_) if bytes_total_ > 0 else bytes_done
      # Time left from bytes when their total is known, otherwise from files.
      if bytes_total_ > 0:
        eta = time_left("bytes", bytes_done, bytes_total_)
      elif files_total > 0:
        eta = time_left("files", files_done, files_total)
    elif active and active["key"] == "upload":
      files_done, files_total = active["count"], active["total"]
    steps = build_steps(marks, unit["startedTs"], running, files_done, files_total, listing_seconds())
    # A transfer under way is syncing even when the client announced no pass for it.
    if state == "synced" and any(s["state"] == "active" and s["key"] != "watch" for s in steps):
      state = "syncing"
    listing_seconds(steps)

  print(json.dumps({
    "ok": True,
    "installed": installed,
    "authenticated": authenticated,
    "enabled": unit["enabled"],
    "running": running,
    "state": state,
    "syncDir": root,
    "lastSyncTs": last_sync,
    "lastError": error,
    "nowTs": now(),
    "filesDone": files_done,
    "filesTotal": files_total,
    "bytesDone": bytes_done,
    "bytesTotal": bytes_total_,
    "etaSec": eta,
    "steps": steps,
    "activity": activity,
  }))


if __name__ == "__main__":
  main()
