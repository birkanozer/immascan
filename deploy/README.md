# ImmaScan deploy files

Install, configuration, the updater and the daily timer are documented in the main README: [Quick start](https://github.com/birkanozer/immascan#quick-start), [Configuration](https://github.com/birkanozer/immascan#configuration), [Updating](https://github.com/birkanozer/immascan#updating).
HTTPS: `compose.proxy.example.yaml` + `Caddyfile` here, see [Reverse proxy with TLS](https://github.com/birkanozer/immascan#reverse-proxy-with-tls).
Optional services (model runner, worker container) and Epson Scan 2: [Optional parts](https://github.com/birkanozer/immascan#optional-parts), [Epson Scan 2](https://github.com/birkanozer/immascan#epson-scan-2).

## CD and DVD reader

ImmaScan can read old backup CDs and DVDs, damaged ones too. The disc goes into a drive on the server or on a Windows or Linux computer in the same network; everything else happens on the Disc page. Data discs, home video DVDs and Video CDs are read; copy-protected films and audio CDs are not.

### A drive on the server

Connect the drive: it appears on the Disc page within a few seconds. The reader is part of `compose.yaml` and runs by default; no pairing is needed.

- **The drive does not appear, or cannot be opened.** `ls -ln /dev/sr*` on the server shows something like `brw-rw---- 1 0 24 11, 0 ... /dev/sr0`. The number after the `0` is the group that may use the drive. 24 (Debian, Ubuntu, Raspberry Pi OS) works as it is; for any other (11 on Fedora, 19 on Alpine), put `IMMASCAN_CDROM_GID=<number>` into `.env` and run `docker compose up -d`.
- **Turn it off.** `IMMASCAN_DISC_READER=0` in `.env`, then `docker compose up -d`. Without a drive it only waits and needs a few MB of memory. On Docker Desktop (Windows, macOS) it cannot reach the computer's drive: use the program for Windows below.
- **Rootless Docker** cannot give a container the machine's `/dev`, so `docker compose up -d` ends with "failed to mount local volume". Set `IMMASCAN_DISC_READER=0` there, before you install or update.
- You can unplug a USB drive and connect it again at any time, and connect more than one. While no drive is connected the container waits; updates work as usual.
- If you set `user:` for `immascan`, set the same for `ripper` in `compose.override.yaml`: it has to read the key in `data/ripper/key`, which the app writes for itself.
- If your override gives `immascan` `network_mode: host`, the name `immascan` does not work between the containers any more. Set `IMMASCAN_URL` of `ripper` to `http://<address of the server>:8470`.
- The container can open the CD and DVD drives of the server, but no disk or other drive, although it sees their names in `/dev`. It has no ports, no capabilities and a read-only file system.
- What it is doing: `docker compose logs ripper`.

### A drive on a Windows computer

You need 64-bit Windows 10 or later. No administrator rights are needed.

1. Download `immascan-ripper_<version>_windows_amd64_setup.exe` from the [latest release](https://github.com/birkanozer/immascan/releases/latest) and open it.
2. Windows probably shows "Windows protected your PC", because the file is not signed yet. Choose "More info", then "Run anyway". This comes again with every new version.
3. The setup installs the program for your user only and opens its window. In ImmaScan, open Settings > Disc readers, choose "Add a computer" and copy the address and the code into that window. Copying the whole Linux command into the first field works too.
4. The program now sits next to the clock, perhaps behind the small arrow there. Insert a disc: it appears on the Disc page of ImmaScan.

- **Smart App Control.** Where this Windows 11 feature is on, it blocks the program, as it blocks other unsigned programs, and it has no exception for a single one. Please do not switch it off for ImmaScan: use a drive on the server or on another computer instead, until there is a signed version.
- **The icon** is grey when paused or not connected, green when ready, blue while reading and orange when a disc is done but parts of it could not be read. Its menu opens the Disc page, pauses reading, and switches off "Start with the computer".
- **Closing the window or quitting loses nothing.** Reading goes on without the window; after quitting it continues where it was when the program runs again. While it reads, the computer does not go to sleep by itself.
- **"Cannot open this drive":** another program may be using the drive; close it and the disc reader tries again by itself. Sign in at the computer itself: over Remote Desktop Windows may refuse the drive.
- **What it is doing:** `%LOCALAPPDATA%\immascan-ripper\log.txt` (paste this into the address bar of Explorer).
- **Update:** the program does not update itself. When the Disc page says that it needs a newer version (the films of a Video CD need one later than v1.31.0), open the new setup file. It closes the running program, keeps the pairing and starts the program again.
- **Remove:** uninstall "ImmaScan Disc Reader" in the Windows settings under Apps. The program, its key and its log are deleted. Then remove the computer in ImmaScan under Settings > Disc readers.
- **https with a certificate authority of your own:** the window has no field for its certificate. Pair in a command prompt: `"%LOCALAPPDATA%\Programs\ImmaScan Disc Reader\immascan-ripper.exe" pair https://<address> <code> --ca-cert root.crt`. The running program picks it up within a minute. How to get that file: [http and https](#http-and-https).
- The program opens no port and talks only to the ImmaScan it is paired with. Its key is in `%LOCALAPPDATA%\immascan-ripper\config.json`.

How far this is tested: on GitHub's Windows machine with a virtual DVD drive, and under Wine on Linux. It has not run with a real drive on a real Windows PC yet; if something does not work there, please [open an issue](https://github.com/birkanozer/immascan/issues).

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
