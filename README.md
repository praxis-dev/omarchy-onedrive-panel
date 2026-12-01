# OneDrive panel for Omarchy

A bar widget for the [Omarchy](https://omarchy.org/) shell that shows what the
[`onedrive`](https://github.com/abraunegg/onedrive) sync client is doing.

- Sync state in the bar, with a panel for details
- A step log of the current pass: checking, downloading, uploading, up to date
- Progress in files and bytes, with an estimate of the time left
- Pause, resume, sync now, open the folder, recent activity
- A checkbox tree of what your OneDrive holds, folders and files, to choose
  what is kept on this computer, each with its size; whatever is unticked
  stays in OneDrive only

The plugin reads local state (systemd, the journal, the sync folder) and
drives the client through `systemctl`. Its one network request of its own is
the folder listing for that tree: see [Folder selection](#folder-selection).

## Requirements

- Omarchy with the Quickshell-based shell
- `onedrive` (abraunegg) 2.5 or later, signed in, running as the user unit
  `onedrive.service`
- Python 3

## Install

```bash
omarchy plugin add https://github.com/praxis-dev/omarchy-onedrive-panel --enable
```

## Remove

```bash
omarchy plugin remove praxis-dev.onedrive-panel
```

That disables the plugin and deletes its folder. The `onedrive` client, its
sign-in and your files are not touched. If you chose folders in the panel, the
`sync_list` file it wrote stays in the client's config folder
(`~/.config/onedrive/`); delete it and run the client once with `--resync` to
sync everything again.

## Folder selection

The tree is read from OneDrive itself, so a folder does not have to exist on
this computer to be offered. For that the plugin asks Microsoft Graph for the
contents of each folder you open, signed in with the refresh token the client
saved in `~/.config/onedrive/`. It only lists folders; it never changes
anything in OneDrive, never writes the refresh token, and keeps the short-lived
access token in `$XDG_RUNTIME_DIR` only. The Microsoft national clouds
(`azure_ad_endpoint`) are not supported for the listing.

Ticking folders or single files writes the client's `sync_list` file and
restarts the client with `--resync`, which the client requires after any filter
change. The drive is re-read (several minutes on a large drive); files already
on disk are not downloaded again. A hand-written `sync_list` is left alone.

Unticking takes an item off this computer: once the client has restarted, the
local copy is moved to the desktop trash (`gio trash`), so a change that had
not been uploaded yet can still be recovered and the space is freed when the
trash is emptied. The item stays in OneDrive. Only what was ticked before is
moved; other things in the sync folder are left alone.

## Development

```bash
python3 tests/status_test.py
python3 tests/folders_test.py
node --test tests/
omarchy plugin validate .
omarchy restart shell   # after changing QML or JS
```

## License

MIT
