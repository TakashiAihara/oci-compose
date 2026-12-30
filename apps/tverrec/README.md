# tverrec

Downloads the TVer series listed in `keyword.conf` (the `configs` block of `docker-compose.yml`) every hour and saves them to a Google Drive folder. No web UI.

## Host setup (outside Coolify)

The Drive folder is mounted on the host by `host/rclone-tver.service`; the container only binds `/mnt/tver-save`.

1. Install rclone from the official `.deb` (the unit uses `Type=notify`, which needs a current rclone) and `fuse3`.
2. As root, configure a remote named `tver` with `type = drive` and `scope = drive.file`, using an OAuth client of its own. With `drive.file` the token only sees what this client created, so a client shared with other remotes would also reach their files.
3. Create the folder with that remote: `rclone mkdir tver:TVerRec`. A folder made in the Drive web UI is not visible to a `drive.file` token.
4. Install the unit: copy `host/rclone-tver.service` to `/etc/systemd/system/`, then `systemctl daemon-reload && systemctl enable --now rclone-tver`.
5. Check: `findmnt /mnt/tver-save` shows `fuse.rclone`, and `rclone lsf tver:TVerRec` lists what the container wrote.

## When the mount is down

The mountpoint is immutable, so writes from the container fail instead of landing on the host disk, and the container healthcheck turns unhealthy. TVerRec records an episode in `history.csv` before fetching it, so an episode missed this way is not retried on its own; remove its line from `history.csv` in the `tverrec-data` volume to fetch it again.
