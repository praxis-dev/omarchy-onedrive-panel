"""Choose which OneDrive folders are kept on this computer.

`list [folder]` prints the subfolders of a folder (the sync root by default)
and the current selection. `apply <json>` writes the selection to the client's
`sync_list` file and restarts the client with the resync it requires after any
filter change. Nothing here deletes or downloads files itself.

A selection is either everything (no `sync_list` file) or a list of folders;
each listed folder is synced with all of its subfolders, and everything else
stays in OneDrive only.
"""

import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import status

MAX_ROWS = 500
MAX_RULES = 500
MAX_NAME_LEN = 255
MAX_DEPTH = 8
HEADER = "# Folders kept on this computer; managed by omarchy-onedrive-panel."
# sync_list globs with "*" and "?" and negates with a leading "!" or "-", so
# a folder whose name could be read as a pattern is not offered.
UNSAFE = re.compile(r'[*?\[\]{}\\\x00-\x1f\x7f]')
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


def parse_sync_list(text):
  """(folders, custom): the folders a managed sync_list names, or custom=True if hand-written."""
  folders = []
  for line in text.splitlines():
    line = line.strip()
    if line == "" or line.startswith("#"):
      continue
    path = clean_folder(line[1:-2]) if line.startswith("/") and line.endswith("/*") else None
    if path is None:
      return [], True
    if path not in folders:
      folders.append(path)
  return folders, False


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


def render_sync_list(folders):
  return HEADER + "\n" + "".join("/%s/*\n" % path for path in folders)


def sync_list_path():
  return status.config_dir() / "sync_list"


def selection():
  """(all, folders, custom) as currently configured."""
  try:
    text = sync_list_path().read_text(encoding="utf-8")
  except OSError:
    return True, [], False
  folders, custom = parse_sync_list(text)
  if custom:
    return False, [], True
  # A sync_list with no rules filters nothing.
  return len(folders) == 0, folders, False


def has_subdirs(path):
  try:
    with os.scandir(path) as entries:
      for entry in entries:
        try:
          if entry.is_dir(follow_symlinks=False):
            return True
        except OSError:
          continue
  except OSError:
    pass
  return False


def list_folders(root, parent):
  """Rows for the subfolders of `parent` ("" is the sync root) that exist on this computer."""
  base = os.path.join(root, parent) if parent else root
  names = []
  try:
    with os.scandir(base) as entries:
      for entry in entries:
        try:
          if entry.is_dir(follow_symlinks=False):
            names.append(entry.name)
        except OSError:
          continue
  except OSError:
    return []
  rows = []
  for name in sorted(names, key=str.casefold)[:MAX_ROWS]:
    path = parent + "/" + name if parent else name
    rows.append({
      "path": path,
      "name": status.CONTROL.sub("", name)[:MAX_NAME_LEN],
      "hasChildren": has_subdirs(os.path.join(base, name)),
      "selectable": clean_folder(path) == path,
    })
  return rows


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


def apply(request, restart=restart_with_resync):
  """Write the selection {"all": bool, "folders": [...]} and restart the client."""
  if not isinstance(request, dict):
    return {"ok": False, "error": "invalid-request"}
  everything = request.get("all") is True
  folders = [] if everything else normalize(request.get("folders"))
  if folders is None:
    return {"ok": False, "error": "invalid-folder"}
  if not everything and not folders:
    return {"ok": False, "error": "nothing-selected"}

  was_all, was_folders, custom = selection()
  if custom:
    return {"ok": False, "error": "custom-sync-list"}
  if was_all == everything and sorted(was_folders) == folders:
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
      temp.write_text(render_sync_list(folders), encoding="utf-8")
      os.replace(temp, path)
  except OSError:
    return {"ok": False, "error": "write-failed"}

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
  return {"ok": True, "changed": True}


def main():
  command = sys.argv[1] if len(sys.argv) > 1 else "list"
  if command == "list":
    parent = sys.argv[2] if len(sys.argv) > 2 else ""
    if parent != "" and clean_folder(parent) is None:
      print(json.dumps({"ok": False, "error": "invalid-folder"}))
      sys.exit(2)
    everything, folders, custom = selection()
    print(json.dumps({
      "ok": True,
      "parent": parent,
      "rows": list_folders(status.sync_dir(), parent),
      "all": everything,
      "folders": folders,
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
