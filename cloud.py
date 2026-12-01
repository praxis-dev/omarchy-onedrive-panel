"""List what a OneDrive folder holds, straight from OneDrive.

The folder tree in the panel has to show folders and files that are not on
this computer, so it cannot be read from the sync folder. This asks Microsoft
Graph, signed in with the refresh token the `onedrive` client already saved.

Besides signing in, the only requests made are folder listings; nothing in
OneDrive is changed. The refresh token is read and never written; the short-lived access token it buys is cached in the user's
runtime directory (memory-backed, private to the user) and nowhere else.
"""

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import status

# The client's own application id and redirect, used unless its config names another.
CLIENT_ID = "d50ca740-c83f-4d1b-b616-12c519384f0c"
REDIRECT = "https://login.microsoftonline.com/common/oauth2/nativeclient"
LOGIN = "https://login.microsoftonline.com/%s/oauth2/v2.0/token"
GRAPH = "https://graph.microsoft.com/v1.0"
TIMEOUT = 15
MAX_ITEMS = 5000
MAX_PAGES = 30
TOKEN_MARGIN = 120
SAFE_ID = re.compile(r"^[A-Za-z0-9!_.-]{1,200}$")


class CloudError(Exception):
  """`code` is one of: signed-out, offline, unsupported, missing, failed."""

  def __init__(self, code):
    super().__init__(code)
    self.code = code


def config_values():
  """The few settings of the client's config file that decide where to ask."""
  values = {}
  try:
    text = (status.config_dir() / "config").read_text(encoding="utf-8", errors="replace")
  except OSError:
    return values
  for line in text.splitlines():
    match = re.match(r'\s*(application_id|azure_tenant_id|azure_ad_endpoint|drive_id)\s*=\s*"([^"]*)"\s*$', line)
    if match:
      values[match.group(1)] = match.group(2).strip()
  return values


def token_cache():
  base = os.environ.get("XDG_RUNTIME_DIR")
  return Path(base) / "omarchy-onedrive-panel" / "token.json" if base else None


def cached_token(key):
  path = token_cache()
  if path is None:
    return ""
  try:
    saved = json.loads(path.read_text(encoding="utf-8"))
    if saved["key"] == key and float(saved["expires"]) - TOKEN_MARGIN > time.time():
      return str(saved["token"])
  except (OSError, ValueError, KeyError, TypeError):
    pass
  return ""


def save_token(key, token, expires_in):
  path = token_cache()
  if path is None:
    return
  try:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = path.with_name("token.json.tmp")
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
      json.dump({"key": key, "token": token, "expires": time.time() + expires_in}, handle)
    os.replace(temp, path)
  except OSError:
    pass


def http_json(url, data=None, headers=None):
  request = urllib.request.Request(url, data=data, headers=headers or {})
  try:
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
      return json.loads(response.read().decode("utf-8"))
  except urllib.error.HTTPError as error:
    if error.code in (400, 401, 403):
      raise CloudError("signed-out")
    if error.code == 404:
      raise CloudError("missing")
    raise CloudError("failed")
  except (urllib.error.URLError, OSError):
    raise CloudError("offline")
  except ValueError:
    raise CloudError("failed")


def access_token(config, fetch=http_json):
  if config.get("azure_ad_endpoint"):
    raise CloudError("unsupported")  # National clouds use other hosts.
  try:
    refresh = (status.config_dir() / "refresh_token").read_text(encoding="utf-8").strip()
  except OSError:
    raise CloudError("signed-out")
  if refresh == "":
    raise CloudError("signed-out")
  client = config.get("application_id") or CLIENT_ID
  tenant = config.get("azure_tenant_id") or "common"
  if not SAFE_ID.match(client) or not SAFE_ID.match(tenant):
    raise CloudError("unsupported")
  # The key ties a cached token to this sign-in without storing the refresh token.
  key = hashlib.sha256(("%s/%s/%s" % (tenant, client, refresh)).encode()).hexdigest()
  token = cached_token(key)
  if token:
    return token
  body = urllib.parse.urlencode({
    "client_id": client,
    "grant_type": "refresh_token",
    "refresh_token": refresh,
    "redirect_uri": REDIRECT,
  }).encode()
  reply = fetch(LOGIN % tenant, data=body)
  token = reply.get("access_token") if isinstance(reply, dict) else None
  if not isinstance(token, str) or token == "":
    raise CloudError("signed-out")
  try:
    expires_in = max(0, min(86400, int(reply.get("expires_in", 0))))
  except (TypeError, ValueError):
    expires_in = 0
  save_token(key, token, expires_in)
  return token


def children_url(config, parent):
  drive = config.get("drive_id") or ""
  if drive and not SAFE_ID.match(drive):
    raise CloudError("unsupported")
  base = GRAPH + ("/drives/" + drive if drive else "/me/drive")
  where = "/root/children" if parent == "" else "/root:/" + urllib.parse.quote(parent, safe="/") + ":/children"
  return base + where + "?$select=name,size,folder,file,package,remoteItem&$top=999"


def item_kind(item):
  """"folder", "file", or None for what the client does not sync as either."""
  if not isinstance(item, dict) or "package" in item:
    return None  # e.g. OneNote notebooks
  remote = item.get("remoteItem") if isinstance(item.get("remoteItem"), dict) else {}
  if "package" in remote:
    return None
  # A shared folder says where it lives; the Personal Vault is a remote item
  # that does not, and the client does not sync it.
  if remote and "webUrl" not in remote:
    return None
  if "folder" in item or "folder" in remote:
    return "folder"
  if "file" in item or "file" in remote:
    return "file"
  return None


def entries(items):
  """(name, is_file, size, has_children) for each usable item, folders first, by name.

  A folder's size is everything inside it, as OneDrive reports it.
  """
  out = []
  for item in items:
    kind = item_kind(item)
    name = item.get("name") if kind else None
    if not isinstance(name, str) or name == "" or "/" in name:
      continue
    remote = item.get("remoteItem") if isinstance(item.get("remoteItem"), dict) else {}
    size = item.get("size") or remote.get("size")
    size = min(status.MAX_BYTES, size) if isinstance(size, int) and not isinstance(size, bool) and size > 0 else 0
    if kind == "file":
      out.append((name, True, size, False))
    else:
      folder = item.get("folder") if isinstance(item.get("folder"), dict) else None
      count = folder.get("childCount") if folder else None
      # A shared folder does not say how many items it holds; let it be opened.
      out.append((name, False, size, count > 0 if isinstance(count, int) else True))
  out.sort(key=lambda entry: (entry[1], entry[0].casefold(), entry[0]))
  return out


def list_children(parent, fetch=http_json):
  """Everything directly inside `parent` ("" is the drive root); raises CloudError."""
  config = config_values()
  token = access_token(config, fetch)
  url = children_url(config, parent)
  items = []
  for _ in range(MAX_PAGES):
    reply = fetch(url, headers={"Authorization": "Bearer " + token})
    if not isinstance(reply, dict) or not isinstance(reply.get("value"), list):
      raise CloudError("failed")
    items.extend(reply["value"])
    url = reply.get("@odata.nextLink")
    # The token goes to Microsoft Graph only, whatever the reply says.
    if not isinstance(url, str) or not url.startswith(GRAPH + "/") or len(items) >= MAX_ITEMS:
      break
  return entries(items[:MAX_ITEMS])
