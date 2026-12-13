# macOS: pull the off-site backup from Google Drive

Third copy of the homelab backups (design decision 2): the lab host keeps 3 days locally
(`/srv/lab/backups/restic-local`), copies to Google Drive (`rclone:gdrive:homelab-restic`, 7 daily / 4 weekly /
3 monthly) and this MacBook mirrors Drive to `~/Backups/homelab-restic` once a day when it is awake.

The Mac never talks to the lab host: no SSH, no Remote Login, no keys. It works while the lab host sleeps.
Everything in the repo is encrypted by restic; the Mac needs the restic password only to restore.

## One-time setup

1. Install rclone: `brew install rclone`.
2. Configure the same Drive remote the lab host uses, named `gdrive`. The OAuth scope is `drive.file`, which only
   sees files created by the same OAuth client, so use the SAME client ID and secret as the lab host's remote
   (Google Cloud Desktop OAuth client, consent screen "In production"):
   `rclone config create gdrive drive client_id <ID> client_secret <SECRET> scope drive.file`
   A browser opens; Google shows "Google hasn't verified this app": Advanced > Go to (unsafe) > Continue. Expected
   for a personal client.
   Check: `rclone lsd gdrive:` lists `homelab-restic` (once the lab host's first off-site copy has run).
3. Install the agent (zsh/bash; in fish replace `$(id -u)` with `(id -u)`):

       mkdir -p ~/Backups/homelab-restic ~/Library/LaunchAgents
       sed -e "s#__HOME__#$HOME#g" -e "s#__RCLONE__#$(command -v rclone)#g" macos/launchd/com.example.homelab-drive-sync.plist > ~/Library/LaunchAgents/com.example.homelab-drive-sync.plist
       plutil -lint ~/Library/LaunchAgents/com.example.homelab-drive-sync.plist
       launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.example.homelab-drive-sync.plist

4. First run now instead of waiting for 12:15: `launchctl kickstart -k gui/$(id -u)/com.example.homelab-drive-sync`,
   then `tail ~/Library/Logs/homelab-drive-sync.log`.
5. Keep the restic password (from the lab host: `sudo cat /root/.config/homelab/restic.pass`) in your password
   manager, NOT in Vaultwarden on the lab host (that is inside the backup it unlocks).

## How it behaves

- Schedule: daily 12:15; if the Mac was asleep, launchd runs it once on wake.
- `rclone sync` mirrors Drive exactly. Files that would be deleted or overwritten (restic prune removes packs)
  go to `~/Backups/homelab-restic-trash/<YYYYMMDD>/` instead, so a wiped or tampered remote cannot silently
  empty the Mac copy. Delete old trash folders by hand now and then.
- The plist holds no secrets; the OAuth token lives in `~/.config/rclone/rclone.conf` (rclone's own file, 0600).

## Restore test from the Mac (optional)

    brew install restic
    restic -r ~/Backups/homelab-restic snapshots
    restic -r ~/Backups/homelab-restic restore latest --target /tmp/homelab-restore-test --include /srv/.lab-snapshots/restic/lab/vaultwarden

Snapshot paths start with `/srv/.lab-snapshots/restic/lab/<app>` (the read-only btrfs snapshot `lab-root
snapshot-srv` makes and the lab host backs up from) and `/home/YOUR_USER/.config/homelab`.

## Remove

    launchctl bootout gui/$(id -u)/com.example.homelab-drive-sync
    rm ~/Library/LaunchAgents/com.example.homelab-drive-sync.plist

`~/Backups/homelab-restic` is left in place.
