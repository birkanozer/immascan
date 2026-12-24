#!/usr/bin/env bash
# Made the clips in apps/api/tests/clips (m37) with Debian's ffmpeg, which can encode what our own
# build only reads. Run again only to change a clip: other encoder versions give other bytes.
#   scripts/make_video_clips.sh [output folder]
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
out=$(realpath "${1:-$repo/apps/api/tests/clips}")
image=immascan-clips
docker build -t "$image" - <<'DOCKERFILE'
FROM debian:trixie-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg xz-utils && rm -rf /var/lib/apt/lists/*
DOCKERFILE
docker run --rm -i --network none --user "$(id -u):$(id -g)" \
  -v "$out:/out" -v "$repo/apps/api/tests/fixtures/faces:/faces:ro" -w /out "$image" bash -euo pipefail <<'EOS'
make() { ffmpeg -nostdin -v error -y -threads 1 "$@" -map_metadata -1 -fflags +bitexact -flags:v +bitexact; }
# every frame differs (moving pattern, frame counter); the sound changes its pitch, so that a shift shows
picture() { echo "testsrc2=s=160x120:r=${2:-25}:d=$1"; }
sound() { echo "aevalsrc=0.3*sin(2*PI*(300+100*t)*t):s=${2:-48000}:d=$1"; }
fields="setfield=tff"
mpeg2=(-c:v mpeg2video -b:v 120k -g 12 -bf 2 -flags +ilme+ildct -aspect 4:3)
ac3=(-c:a ac3 -b:a 48k -ac 1)

make -f lavfi -i "$(picture 6)" -f lavfi -i "$(sound 6)" -vf $fields "${mpeg2[@]}" "${ac3[@]}" -f dvd dvd_ac3.vob
for bits in 16:s16:3.2 24:s32:3.2; do
  IFS=: read -r depth format seconds <<< "$bits"
  make -f lavfi -i "$(picture "$seconds")" -f lavfi -i "$(sound "$seconds")" -vf $fields "${mpeg2[@]}" \
    -c:a pcm_dvd -sample_fmt "$format" -ac 1 -f dvd "dvd_lpcm$depth.vob"
done
# one title of three recordings: each starts its clock again
for n in 1:4:0 2:3:90 3:3:180; do
  IFS=: read -r i seconds hue <<< "$n"
  make -f lavfi -i "$(picture "$seconds")" -f lavfi -i "$(sound "$seconds")" -vf "hue=h=$hue,$fields" \
    "${mpeg2[@]}" "${ac3[@]}" -f dvd "title_$i.vob"
done
# what a scratched disc leaves: the first 8 sectors and 20 in the middle were not read
cp dvd_ac3.vob dvd_damaged.vob
dd if=/dev/zero of=dvd_damaged.vob bs=2048 count=8 conv=notrunc status=none
dd if=/dev/zero of=dvd_damaged.vob bs=2048 seek=70 count=20 conv=notrunc status=none

# a film of a Video CD without its sector headers
make -f lavfi -i "$(picture 8)" -f lavfi -i "$(sound 8 44100)" -vf scale=352:288,setsar=12/11 -c:v mpeg1video -b:v 120k -maxrate 1150k \
  -bufsize 320k -g 12 -bf 2 -c:a mp2 -b:a 224k -ac 2 -packetsize 2324 -muxrate 1411200 -f vcd vcd.mpg
xz -6 -f vcd.mpg

make -f lavfi -i "$(picture 6)" -f lavfi -i "$(sound 6)" -c:v libxvid -b:v 120k -bf 2 -g 50 -c:a libmp3lame -b:a 48k -ac 1 \
  -f avi xvid_packed.avi
make -f lavfi -i "$(picture 6)" -f lavfi -i "$(sound 6 44100)" -c:v msmpeg4v3 -vtag DIV3 -b:v 120k -g 50 \
  -c:a libmp3lame -b:a 48k -ac 1 -f avi divx3.avi
make -f lavfi -i "$(picture 4 15)" -f lavfi -i "$(sound 4 22050)" -c:v mjpeg -q:v 16 -pix_fmt yuvj422p -c:a adpcm_ima_wav \
  -ac 1 -f avi mjpeg_adpcm.avi
make -f lavfi -i "$(picture 6)" -f lavfi -i "$(sound 6)" -vf $fields -c:v libx264 -b:v 120k -g 25 -bf 2 \
  -flags +ilme+ildct -x264-params tff=1:threads=1 -pix_fmt yuv420p "${ac3[@]}" -f mpegts -mpegts_m2ts_mode 1 avchd.mts
make -f lavfi -i "$(picture 6)" -f lavfi -i "$(sound 6)" -c:v libx264 -b:v 120k -g 25 -x264-params threads=1 \
  -pix_fmt yuv420p -c:a aac -b:a 48k -ac 1 -f mp4 h264_aac.mp4
make -f lavfi -i "$(picture 6)" -f lavfi -i "$(sound 6 44100)" -c:v wmv2 -b:v 120k -g 50 -c:a wmav2 -b:a 48k -ac 1 \
  -f asf wmv2.wmv
# with a date, and texts; the phone's sound is 2 s of silence, as no encoder for it is in Debian
make -f lavfi -i "$(picture 1)" -f lavfi -i "$(sound 1 44100)" -c:v wmv2 -b:v 60k -c:a wmav2 -b:a 48k -ac 1 \
  -metadata title="Yaz tatili" -metadata author="Fatma Kaya" -metadata creation_time=2004-08-14T15:22:31Z -f asf camera.wmv
{ printf '#!AMR\n'; for _ in $(seq 100); do printf '\x3c'; head -c 31 /dev/zero; done; } > phone.amr
make -f lavfi -i "$(picture 2 15)" -f amr -i phone.amr -c:v h263 -s 176x144 -b:v 60k -c:a copy \
  -metadata creation_time=2004-08-14T15:22:31Z -f 3gp phone.3gp
rm phone.amr
# DV has one size and 3.6 MB a second whatever it shows: flat colours and xz make it small enough for git
make -f lavfi -i "color=0x204060:s=720x576:r=25:d=4" -f lavfi -i "color=0xc0a020:s=96x96:r=25:d=4" \
  -f lavfi -i "anullsrc=r=48000:cl=stereo:d=4" -filter_complex "overlay=x=4*n:y=2*n,setsar=16/15" \
  -c:v dvvideo -pix_fmt yuv420p -c:a pcm_s16le -shortest -f dv dv.dv
xz -6 -f dv.dv
# a camcorder's date inside the picture stream, in every key frame (H.264) and every frame (DV)
ffmpeg -nostdin -v error -y -i avchd.mts -t 2 -map 0 -c copy -fflags +bitexact -f mpegts -mpegts_m2ts_mode 1 -bsf:v \
  "h264_metadata=sei_user_data=17ee8c60-f84d-11d9-8cd6-0800200c9a66+MDPM$(printf '\x02\x18\x02\x20\x04\x08\x19\x14\x15\x22\x31')" camera.mts
ffmpeg -nostdin -v error -y -f lavfi -i "color=0x204060:s=720x576:r=25:d=0.4" -f lavfi -i "anullsrc=r=48000:cl=stereo:d=0.4" \
  -vf setsar=16/15 -c:v dvvideo -pix_fmt yuv420p -c:a pcm_s16le -shortest -metadata creation_time=2004-08-14T15:22:31Z -f dv camera.dv
ffmpeg -nostdin -v error -y -i camera.dv -c copy -fflags +bitexact -f avi camera_dv.avi
rm camera.dv
xz -6 -f camera_dv.avi
# two people; the second one goes away between 6 and 7 s
make -f lavfi -i "color=0x808080:s=640x480:r=25:d=12" -loop 1 -framerate 25 -i /faces/armstrong.jpg \
  -loop 1 -framerate 25 -i /faces/twain.jpg -filter_complex \
  "[1]crop=330:400:430:150,scale=-2:260[a];[2]crop=iw:900:0:60,scale=-2:260[b];[0][a]overlay=x=20+8*t:y=60+6*t[c];
   [c][b]overlay=x='360-8*t+if(gt(t,6),(t-6)*400,0)':y=150-6*t:eof_action=pass" \
  -t 12 -an -c:v libx264 -crf 27 -g 25 -x264-params threads=1 -pix_fmt yuv420p -f mp4 faces.mp4
# 4K: the largest pictures that are let in
make -f lavfi -i "testsrc2=s=3840x2160:r=5:d=5" -c:v libx264 -crf 45 -g 10 -sc_threshold 0 -bf 2 -refs 5 -x264-params threads=1 \
  -pix_fmt yuv420p -f mp4 uhd.mp4
ls -la
EOS
