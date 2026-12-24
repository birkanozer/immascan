# Media of the e2e run

| File | What it is | Licence |
|---|---|---|
| title.vob | a DVD title, 8 s: the first part of `apps/api/tests/clips/faces.mp4` (two portraits that move over grey) and a tone | portraits public domain (`apps/api/tests/fixtures/faces/SOURCES.md`), the rest repository licence |

Made with the image of `scripts/make_video_clips.sh`: `ffmpeg -i faces.mp4 -f lavfi -i sine=300:r=48000:d=8 -t 8 -vf "scale=352:288,setsar=12/11"
-c:v mpeg2video -b:v 250k -g 12 -bf 2 -c:a ac3 -b:a 48k -ac 1 -map_metadata -1 -fflags +bitexact -flags:v +bitexact -f dvd title.vob`
