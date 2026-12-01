# Used Item Tracker

A small, single-user inventory for second-hand sales in Switzerland. Save titles, descriptions, condition, pickup and shipping details, private notes, and original photos. Copy listing text and download photos when you post on Anibis or Ricardo.

Record the asking price, date first listed, and optional listing link for each marketplace. Updating a price adds a dated entry to that marketplace’s history. In the inventory, **Longest listed** sorts by the oldest recorded listing date for each unsold item. Listings aged 30 days or more are highlighted. Mark an item sold to remove it from the active listings filter. Enter and update marketplace information by hand.

## Start on Debian

The app uses Python 3.11 or later, SQLite, and the system timezone database. It has no third-party packages or build step.

From the project directory, generate a password once and start the server.

```sh
umask 077
mkdir -p data
test -s data/tracker.password || python3 -c 'import secrets; print(secrets.token_urlsafe(24))' > data/tracker.password
python3 app.py --password-file data/tracker.password
```

The server listens on `127.0.0.1:8787`. Sign in as `seller` with the password in `data/tracker.password`. Use the `--data-dir` option to keep the database outside the checkout. Use `--port` to change the listening port and `--username` to change the login.

## Open it from another device

Run this on your computer using the same SSH host and username you normally use to connect to your VPS.

```sh
ssh -N -L 8787:127.0.0.1:8787 debian@YOUR_VPS
```

Leave SSH running and open [http://127.0.0.1:8787](http://127.0.0.1:8787) in your browser.

## Serve over HTTPS

Point your hostname at the VPS with a DNS A record and make TCP ports 80 and 443 reachable. The [Caddy configuration](deploy/Caddyfile) for `anibis.marco42.ch` proxies requests over HTTPS to the loopback listener while preserving the tracker login. Caddy obtains and renews the Let’s Encrypt certificate automatically. Change the hostname when deploying under another domain.

On a dedicated Debian VPS with Caddy installed, use the included file.

```sh
sudo install -m 0644 deploy/Caddyfile /etc/caddy/Caddyfile
sudo caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
sudo systemctl reload caddy
```

If Caddy already serves other sites, add the tracker block to the existing configuration. With another HTTPS reverse proxy, allow request bodies of at least 12 MiB for photo uploads.

## Run at startup

On a VPS with a running systemd user manager, save this as `~/.config/systemd/user/used-item-tracker.service`. Replace the paths with your actual checkout and data directory.

```ini
[Unit]
Description=Used Item Tracker

[Service]
ExecStart=/usr/bin/python3 /absolute/path/used-item-tracker/app.py --data-dir /absolute/path/tracker-data --password-file /absolute/path/tracker-data/tracker.password
Restart=on-failure
UMask=0077

[Install]
WantedBy=default.target
```

```sh
systemctl --user daemon-reload
systemctl --user enable --now used-item-tracker
```

To start the service at boot and keep it running after logout, enable lingering for your account if your VPS allows it.

```sh
loginctl enable-linger "$USER"
```

## Data and backups

The SQLite database `tracker.sqlite3` stores items, price history, and the original photo bytes. Each item can store 16 photos at up to 12 MiB each. For a consistent backup while the app is running, use SQLite’s backup API and keep the resulting file somewhere private.

```sh
umask 077
python3 -c 'import sqlite3, sys; src = sqlite3.connect(sys.argv[1]); dst = sqlite3.connect(sys.argv[2]); src.backup(dst); dst.close(); src.close()' data/tracker.sqlite3 /path/to/tracker-backup.sqlite3
```
