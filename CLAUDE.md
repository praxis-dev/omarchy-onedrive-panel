# OneDrive panel (Omarchy plugin `praxis-dev.onedrive-panel`)

Public, open-source project. Keep personal details (names, email, real folder
or file names from the author's drive) out of code, tests, and commits.

## Layout

- `Panel.qml` — the bar widget and its panel
- `Service.qml` — polls `status.py`, follows the client's journal live, runs commands
- `Model.js` — pure parsing and labels; tested with `node --test`
- `status.py` — reads systemd, the journal and the sync folder; prints JSON. While the client is offline it also looks up OneDrive's host name to tell when the network is back
- `folders.py` — lists a folder's contents and writes the client's `sync_list`
- `cloud.py` — reads folder contents from Microsoft Graph with the client's saved sign-in
- `i18n/en.json` — every user-facing string

## Rules

- Every `Text` sets `textFormat: Text.PlainText` on the line after `Text {`.
- Strings go through `strings.t`; numbers through `Commons.I18n.formatNumber`.
- Never edit `/usr/share/omarchy`.
- QML and JS changes need `omarchy restart shell`; the Python helpers run fresh on each poll.
- `journalctl --grep` with `-n` prints newest first.
- Do not write test files into the user's real OneDrive folder without asking.
- `cloud.py` only signs in and lists folders, talks only to Microsoft's hosts, changes nothing in OneDrive, and never prints a token or writes the refresh token.
- Tests make no network requests; pass a fake `fetch` or `children`.

## Checks

```bash
python3 tests/status_test.py && python3 tests/folders_test.py && node --test tests/ && omarchy plugin validate .
omarchy-shell praxis-dev.onedrive-panel progress   # "<progress> eta N step <active step>"
```

`omarchy plugin validate` rejects the symlink in `~/.config/omarchy/plugins`;
run it on this folder.
