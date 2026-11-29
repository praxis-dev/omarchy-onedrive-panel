#!/bin/bash

# Sign the onedrive client in to a Microsoft account, then offer to start
# syncing. Run in a terminal: the client prints a sign-in link and waits for
# the address the browser lands on to be pasted back.

token="${XDG_CONFIG_HOME:-$HOME/.config}/onedrive/refresh_token"

if ! command -v onedrive >/dev/null; then
  echo "The onedrive client is not installed."
  exit 1
fi

if [[ ! -s $token ]]; then
  echo "Sign in to OneDrive"
  echo
  echo "1. Open the link below in your browser and sign in."
  echo "2. You land on a blank page. Copy its whole address."
  echo "3. Paste that address here and press Enter."
  echo
  onedrive
  echo
fi

if [[ ! -s $token ]]; then
  echo "Sign-in did not complete. Run this again from the OneDrive panel."
  exit 1
fi

echo "Signed in to OneDrive."
echo
echo "Syncing keeps a full copy of your OneDrive in ~/OneDrive (or the"
echo "sync_dir set in ~/.config/onedrive/config), downloading everything"
echo "the first time."
echo
read -r -p "Start syncing now, and at every login? [Y/n] " answer
if [[ -z $answer || $answer =~ ^[Yy] ]]; then
  systemctl --user enable --now onedrive.service
  echo "OneDrive is syncing. Watch progress in the bar panel."
else
  echo "Not started. Turn syncing on from the OneDrive panel when ready."
fi
