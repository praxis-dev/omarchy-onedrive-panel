"""Choose which OneDrive folders and files are kept on this computer.

`list [folder]` prints what a folder holds in OneDrive (the drive root by
default), read from OneDrive itself so that nothing has to exist on this
computer to be offered, and the current selection. `apply <json>` writes the
selection to the client's `sync_list` file and restarts the client with the
resync it requires after any filter change. What was kept here and is no
longer selected is then moved to the trash on this computer; it stays in
OneDrive. Nothing here downloads files or changes OneDrive itself.

A selection is either everything (no `sync_list` file) or a list of folders
and files; each listed folder is synced with all of its subfolders, and
everything else stays in OneDrive only.
"""

import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cloud
import status

MAX_ROWS = 500
MAX_RULES = 500
MAX_NAME_LEN = 255
MAX_DEPTH = 8
HEADER = "# Folders kept on this computer; managed by omarchy-onedrive-panel."
# sync_list globs with "*" and "?" and negates with a leading "!" or "-", so
# a folder whose name could be read as a pattern is not offered.
UNSAFE = re.compile(r'[*?\[\]{}\\\x00-\x1f\x7f]')
RESYNC_WAIT = 45
TRASH_BATCH = 200
DROPIN_NAME = "90-onedrive-panel-resync.conf"
DROPIN = "[Service]\nExecStart=\nExecStart=/usr/bin/onedrive --monitor --resync --resync-auth\n"


def clean_folder(raw):
  """A folder path relative to the sync dir that a sync_list rule can name, or None."""
  if not isinstance(raw, str) or raw == "":
    return None
  if UNSAFE.search(raw) or status.clean_relative(raw) != raw:
    return None
  parts = raw.split("/")
  if len(parts) > MAX_DEPTH or any(len(part) > MAX_NAME_LEN or part != part.strip() for part in parts):
    return None
  return raw


def clean_file(raw):
  """A file path a sync_list rule can name, or None; one level deeper than a folder may be."""
  if not isinstance(raw, str) or "/" not in raw:
    return raw if clean_folder(raw) == raw else None
  parent, _, name = raw.rpartition("/")
  if clean_folder(parent) != parent or clean_folder(name) != name:
    return None
  return raw


def parse_sync_list(text):
  """(folders, files, custom): what a managed sync_list names, or custom=True if hand-written."""
  folders = []
  files = []
  # Without the panel's header a bare path could be a hand-written folder rule.
  managed = text.splitlines()[:1] == [HEADER]
  for line in text.splitlines():
    line = line.strip()
    if line == "" or line.startswith("#"):
      continue
    if line.startswith("/") and line.endswith("/*"):
      path = clean_folder(line[1:-2])
      into = folders
    else:
      path = clean_file(line[1:]) if managed and line.startswith("/") else None
      into = files
    if path is None:
      return [], [], True
    if path not in into:
      into.append(path)
  return folders, files, False


def normalize(paths):
  """Valid, unique, sorted folders with those under another listed folder dropped; None if invalid."""
  if not isinstance(paths, list) or len(paths) > MAX_RULES:
    return None
  cleaned = set()
  for raw in paths:
    path = clean_folder(raw)
    if path is None:
      return None
    cleaned.add(path)
  return sorted(path for path in cleaned
                if not any(path.startswith(other + "/") for other in cleaned))


def normalize_files(paths, folders):
  """Valid, unique, sorted files that no listed folder already covers; None if invalid."""
  if paths is None:
    return []
  if not isinstance(paths, list) or len(paths) > MAX_RULES:
    return None
  cleaned = set()
  for raw in paths:
    path = clean_file(raw)
    if path is None or path in folders:
      return None
    cleaned.add(path)
  return sorted(path for path in cleaned
                if not any(path.startswith(folder + "/") for folder in folders))


def render_sync_list(folders, files=()):
  return HEADER + "\n" + "".join("/%s/*\n" % path for path in folders) + "".join("/%s\n" % path for path in files)


def sync_list_path():
  return status.config_dir() / "sync_list"


def selection():
  """(all, folders, files, custom) as currently configured."""
  try:
    text = sync_list_path().read_text(encoding="utf-8")
  except OSError:
    return True, [], [], False
  folders, files, custom = parse_sync_list(text)
  if custom:
    return False, [], [], True
  # A sync_list with no rules filters nothing.
  return len(folders) + len(files) == 0, folders, files, False


def list_folders(parent, children=cloud.list_children):
  """(rows, more): what `parent` ("" is the drive root) holds in OneDrive; raises cloud.CloudError."""
  found = children(parent)
  rows = []
  for name, is_file, size, has_children in found[:MAX_ROWS]:
    path = parent + "/" + name if parent else name
    rows.append({
      "path": path,
      "name": status.CONTROL.sub("", name)[:MAX_NAME_LEN],
      "file": is_file,
      "size": size,
      "hasChildren": has_children,
      "selectable": (clean_file(path) if is_file else clean_folder(path)) == path,
    })
  return rows, max(0, len(found) - MAX_ROWS)


def covered(path, folders, files):
  """True when the selection keeps `path` on this computer."""
  return path in files or any(path == folder or path.startswith(folder + "/") for folder in folders)


def holds(path, folders, files):
  """True when something the selection names lies inside `path`."""
  return any(item.startswith(path + "/") for item in list(folders) + list(files))


def unticked_paths(root, old, new):
  """What `old` kept under `root` and `new` does not, as paths relative to `root`.

  `old` and `new` are (all, folders, files). A folder goes as a whole when
  nothing in it is still selected; what was never selected is left alone.
  """
  if new[0]:
    return []
  found = []

  def visit(rel):
    try:
      with os.scandir(os.path.join(root, rel) if rel else root) as listing:
        entries = sorted(listing, key=lambda entry: entry.name)
    except OSError:
      return
    for entry in entries:
      path = rel + "/" + entry.name if rel else entry.name
      try:
        is_dir = entry.is_dir(follow_symlinks=False)
      except OSError:
        continue
      if covered(path, new[1], new[2]):
        continue
      if is_dir and holds(path, new[1], new[2]):
        visit(path)
      elif old[0] or covered(path, old[1], old[2]):
        found.append(path)
      elif is_dir and holds(path, old[1], old[2]):
        visit(path)

  visit("")
  return found


def resync_started(since):
  """True once the client, started after `since`, has dropped its record of what was synced.

  From then on it knows the unticked items only as excluded paths, so taking
  them off this computer cannot be read as a deletion to repeat in OneDrive.
  """
  for _ in range(RESYNC_WAIT):
    code, out = status.run(["journalctl", "--user", "-u", status.UNIT, "--since", "@%d" % int(since),
                            "--grep", status.RESYNC, "-n", "1", "-o", "cat"], timeout=10)
    if code == 0 and status.RESYNC in out:
      return True
    time.sleep(1)
  return False


def move_to_trash(paths):
  """Move absolute paths to the desktop trash; True if every one went."""
  for start in range(0, len(paths), TRASH_BATCH):
    code, _ = status.run(["gio", "trash", "--"] + paths[start:start + TRASH_BATCH], timeout=300)
    if code != 0:
      return False
  return True


def remove_unticked(old, new, since, started=resync_started, trash=move_to_trash, root=None):
  """Take what was just unticked off this computer. (items moved, all moved)."""
  root = root or status.sync_dir()
  if root in ("/", str(Path.home())) or not os.path.isdir(root):
    return 0, False
  paths = unticked_paths(root, old, new)
  if not paths:
    return 0, True
  if not started(since) or not trash([os.path.join(root, path) for path in paths]):
    return 0, False
  # Folders that only led to what was moved are left empty; take those too.
  for path in paths:
    parent = os.path.dirname(path)
    while parent and not covered(parent, new[1], new[2]) and not holds(parent, new[1], new[2]):
      try:
        os.rmdir(os.path.join(root, parent))
      except OSError:
        break
      parent = os.path.dirname(parent)
  return len(paths), True


def restart_with_resync():
  """Restart the client once with --resync; later restarts use the stock unit."""
  base = os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config")
  dropin_dir = Path(base) / "systemd" / "user" / (status.UNIT + ".d")
  dropin = dropin_dir / DROPIN_NAME
  systemctl = ["systemctl", "--user"]
  status.run(systemctl + ["stop", status.UNIT], timeout=120)
  code = 1
  try:
    dropin_dir.mkdir(parents=True, exist_ok=True)
    dropin.write_text(DROPIN)
    status.run(systemctl + ["daemon-reload"], timeout=30)
    # The stock unit sleeps 15 seconds before the client starts.
    code, _ = status.run(systemctl + ["start", status.UNIT], timeout=90)
  except OSError:
    pass
  finally:
    try:
      dropin.unlink()
      dropin_dir.rmdir()  # Only succeeds when no other drop-in lives there.
    except OSError:
      pass
    status.run(systemctl + ["daemon-reload"], timeout=30)
  return code == 0


def apply(request, restart=restart_with_resync, remove=remove_unticked):
  """Write the selection {"all": bool, "folders": [...], "files": [...]} and restart the client."""
  if not isinstance(request, dict):
    return {"ok": False, "error": "invalid-request"}
  everything = request.get("all") is True
  folders = [] if everything else normalize(request.get("folders"))
  if folders is None:
    return {"ok": False, "error": "invalid-folder"}
  files = [] if everything else normalize_files(request.get("files"), folders)
  if files is None:
    return {"ok": False, "error": "invalid-file"}
  if not everything and not folders and not files:
    return {"ok": False, "error": "nothing-selected"}

  was_all, was_folders, was_files, custom = selection()
  if custom:
    return {"ok": False, "error": "custom-sync-list"}
  if was_all == everything and sorted(was_folders) == folders and sorted(was_files) == files:
    return {"ok": True, "changed": False}

  path = sync_list_path()
  try:
    before = path.read_text(encoding="utf-8")
  except OSError:
    before = None
  try:
    path.parent.mkdir(parents=True, exist_ok=True)
    if before is not None:
      path.with_name("sync_list.bak.%d" % int(time.time())).write_text(before, encoding="utf-8")
    if everything:
      path.unlink(missing_ok=True)
    else:
      temp = path.with_name("sync_list.onedrive-panel.tmp")
      temp.write_text(render_sync_list(folders, files), encoding="utf-8")
      os.replace(temp, path)
  except OSError:
    return {"ok": False, "error": "write-failed"}

  since = time.time()
  if not restart():
    # Put the old selection back so a plain start works again.
    try:
      if before is None:
        path.unlink(missing_ok=True)
      else:
        path.write_text(before, encoding="utf-8")
    except OSError:
      pass
    status.run(["systemctl", "--user", "start", status.UNIT], timeout=90)
    return {"ok": False, "error": "restart-failed"}
  removed, clean = remove((was_all, was_folders, was_files), (everything, folders, files), since)
  return {"ok": True, "changed": True, "removed": removed, "leftover": not clean}


def main():
  command = sys.argv[1] if len(sys.argv) > 1 else "list"
  if command == "list":
    parent = sys.argv[2] if len(sys.argv) > 2 else ""
    if parent != "" and clean_folder(parent) is None:
      print(json.dumps({"ok": False, "error": "invalid-folder"}))
      sys.exit(2)
    everything, folders, files, custom = selection()
    try:
      rows, more = list_folders(parent)
    except cloud.CloudError as error:
      print(json.dumps({"ok": False, "error": error.code, "parent": parent}))
      sys.exit(1)
    print(json.dumps({
      "ok": True,
      "parent": parent,
      "rows": rows,
      "more": more,
      "all": everything,
      "folders": folders,
      "files": files,
      "custom": custom,
    }))
  elif command == "apply" and len(sys.argv) > 2:
    try:
      request = json.loads(sys.argv[2])
    except ValueError:
      request = None
    result = apply(request)
    print(json.dumps(result))
    sys.exit(0 if result["ok"] else 1)
  else:
    print(json.dumps({"ok": False, "error": "usage"}))
    sys.exit(2)


if __name__ == "__main__":
  main()
