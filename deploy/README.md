# ImmaScan deploy files

Install, configuration, the updater and the daily timer are documented in the main README: [Quick start](https://github.com/birkanozer/immascan#quick-start), [Configuration](https://github.com/birkanozer/immascan#configuration), [Updating](https://github.com/birkanozer/immascan#updating).
HTTPS: `compose.proxy.example.yaml` + `Caddyfile` here, see [Reverse proxy with TLS](https://github.com/birkanozer/immascan#reverse-proxy-with-tls).
Optional services (model runner, worker container) and Epson Scan 2: [Optional parts](https://github.com/birkanozer/immascan#optional-parts), [Epson Scan 2](https://github.com/birkanozer/immascan#epson-scan-2).

## CD and DVD reader

ImmaScan can read old backup CDs and DVDs, damaged ones too. The disc goes into a drive on the server or on a Linux computer in the same network; everything else happens on the Disc page. Only data discs are read: no copy-protected films, no audio CDs.

### A drive on the server

1. Connect the drive and check that it is there: `ls -ln /dev/sr*` shows something like `brw-rw---- 1 0 24 11, 0 ... /dev/sr0`. The number after the `0` is the group that may use the drive (24 here).
2. Add this to `.env` next to `compose.yaml` (if `COMPOSE_PROFILES` already has a value, separate them with a comma: `worker,ripper`):

   ```
   COMPOSE_PROFILES=ripper
   # only if the group from step 1 is not 24:
   # IMMASCAN_CDROM_GID=11
   ```

3. Run `docker compose up -d`. The drive appears on the Disc page within a few seconds; no pairing is needed.

- You can unplug a USB drive and connect it again at any time, and connect more than one. While no drive is connected the container waits; updates work as usual.
- If you set `user:` for `immascan`, set the same for `ripper` in `compose.override.yaml`: it has to read the key in `data/ripper/key`, which the app writes for itself.
- If your override gives `immascan` `network_mode: host`, the name `immascan` does not work between the containers any more. Set `IMMASCAN_URL` of `ripper` to `http://<address of the server>:8470`.
- The container can open the CD and DVD drives of the server, but no disk or other drive, although it sees their names in `/dev`. It has no ports, no capabilities and a read-only file system.
- What it is doing: `docker compose logs ripper`.

### A drive on a Linux computer

1. Download the file for your computer from the [latest release](https://github.com/birkanozer/immascan/releases/latest): `amd64` for a normal PC, `arm64` for a Raspberry Pi.

   On Debian, Ubuntu and similar systems take the `.deb`:

   ```
   sudo apt install ./immascan-ripper_*_linux_amd64.deb
   ```

   Elsewhere take the `.tar.gz`; the program needs nothing else installed:

   ```
   tar xf immascan-ripper_*_linux_amd64.tar.gz
   mkdir -p ~/.local/bin ~/.config/systemd/user
   cp immascan-ripper/immascan-ripper ~/.local/bin/
   cp immascan-ripper/immascan-ripper.service ~/.config/systemd/user/
   ```

   If the shell does not find `immascan-ripper` then, type `~/.local/bin/immascan-ripper`.

2. In ImmaScan, open Settings > Disc readers and choose "Add a computer". It shows a code that is valid for 10 minutes.
3. Pair the computer, with the address you open ImmaScan with and that code:

   ```
   immascan-ripper pair http://<address of the server>:8470 <code>
   ```

   If the name of the server is not found, use its IP address.
4. Start the reader, now and at every login:

   ```
   systemctl --user daemon-reload
   systemctl --user enable --now immascan-ripper
   ```

   To try it first without the service, run `immascan-ripper run` in a terminal. To keep it running while nobody is logged in: `sudo loginctl enable-linger $USER`.

- **"cannot open /dev/sr0: Permission denied":** add yourself to the group that owns the drive, `sudo usermod -aG cdrom $USER` (on some systems the group is `optical`), and restart the computer.
- **What it is doing:** `journalctl --user -u immascan-ripper -f`.
- **Update:** install the new file the same way, then `systemctl --user restart immascan-ripper`. The Disc page says when a computer needs a newer version.
- **Remove:** "Remove" the computer in Settings > Disc readers. Its key stops working at once; the program stops reading and says so in its log. To use the computer again, get a new code and run `pair` again; the running service picks up the new key within a minute.
- The program opens no port and talks only to the ImmaScan it is paired with. Its key is in `~/.config/immascan-ripper/config.json`, readable only by you.

### http and https

Over `http://` everything, the computer's key and the contents of the discs included, crosses your network unencrypted. Anyone who can listen there could take the key; with it they could pretend to be that computer and send wrong disc data, but not see your photos or log in. In a home network you trust that is usually fine. On the server itself (the `ripper` container) the traffic stays inside the machine.

For https, put ImmaScan behind a [reverse proxy with TLS](https://github.com/birkanozer/immascan#reverse-proxy-with-tls) and pair with the https address. The Caddy example there uses a certificate authority of its own, so give the reader its root certificate:

```
# on the server
docker compose cp caddy:/data/caddy/pki/authorities/local/root.crt .
# on the computer with the drive, after copying root.crt there
immascan-ripper pair https://immascan.lan <code> --ca-cert root.crt
```

The certificate is stored with the key, so the file is not needed afterwards. With `--ca-cert` the reader uses https only and trusts only that authority; it never follows a redirect to another address. A computer that was paired over http has to be paired again to change to https (and remove the old entry).
