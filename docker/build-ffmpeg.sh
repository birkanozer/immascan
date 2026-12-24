#!/bin/sh
# Builds our own ffmpeg and ffprobe for $2 (amd64 | arm64) on any build machine without emulation: only
# what the video formats of old discs need, no network code, LGPL. docker/Dockerfile runs it in two
# steps: `packages` only downloads, `build` only compiles the source in the current folder. Output in /out.
set -eu
case "$2" in
  amd64) cpu=x86_64 pkgs="gcc-x86-64-linux-gnu libc6-dev-amd64-cross" ;;
  arm64) cpu=aarch64 pkgs="gcc-aarch64-linux-gnu libc6-dev-arm64-cross" ;;
  *) echo "unknown architecture: $2" >&2; exit 2 ;;
esac
build_arch=$(dpkg --print-architecture)

if [ "$1" = packages ]; then
  # the machine's own compiler comes with its own headers
  if [ "$build_arch" = "$2" ]; then pkgs="gcc libc6-dev"; else dpkg --add-architecture "$2"; fi
  apt-get update
  # gcc: some build steps run on this machine
  # shellcheck disable=SC2086
  apt-get install -y --no-install-recommends $pkgs gcc libc6-dev make nasm xz-utils "zlib1g-dev:$2"
  exit
fi

# Never --enable-gpl or --enable-nonfree; the image build and the tests check the finished binary.
set -- --prefix=/usr --toolchain=hardened \
  --disable-everything --disable-network --disable-autodetect --enable-zlib --disable-doc \
  --disable-ffplay --disable-avdevice --disable-debug \
  --enable-protocol=file,pipe \
  --enable-demuxer=mpegps,mpegts,mpegvideo,avi,mov,matroska,asf,dv,m4v,h264 \
  --enable-muxer=mp4,mov,null,image2,image2pipe,framemd5,streamhash,rawvideo,mpegts \
  --enable-decoder=mpeg1video,mpeg2video,mpeg4,msmpeg4v1,msmpeg4v2,msmpeg4v3,h263,h263i,h263p,h264,hevc,mjpeg,mjpegb,dvvideo,wmv1,wmv2,wmv3,vc1,cinepak,indeo2,indeo3,indeo4,indeo5,rawvideo,svq1,svq3,vp8,vp9,huffyuv,msvideo1,rpza,msrle \
  --enable-decoder='pcm_*,adpcm_*,ac3,eac3,mp2,mp3,aac,wmav1,wmav2,amrnb,amrwb,vorbis,opus,qdm2,gsm,gsm_ms' \
  --enable-parser=mpegvideo,mpeg4video,h263,h264,hevc,mjpeg,ac3,mpegaudio,aac,vc1,dvd_nav,dvdsub,vp8,vp9 \
  --enable-bsf=mpeg4_unpack_bframes,h264_mp4toannexb,hevc_mp4toannexb,extract_extradata,aac_adtstoasc,null,setts \
  --enable-encoder=mjpeg,rawvideo,pcm_s16le,pcm_s16be,pcm_s24le,pcm_s24be \
  --enable-filter=scale,estdif,select,null,anull,format,setsar,aresample \
  --arch="$cpu" --target-os=linux --enable-cross-compile --cross-prefix="$cpu-linux-gnu-"
./configure "$@"
make -j2 ffmpeg ffprobe
mkdir -p /out
cp ffmpeg ffprobe COPYING.LGPLv2.1 /out/
{
  echo "ffmpeg and ffprobe in this folder are FFmpeg $(cat RELEASE), unchanged, under the LGPL 2.1 or later"
  echo "(COPYING.LGPLv2.1). ImmaScan runs them as separate programs. Source: $FFMPEG_URL"
  echo "Build script: docker/build-ffmpeg.sh in https://github.com/birkanozer/immascan. Configured with:"
  printf '%s\n' "$*"
  echo
  cat LICENSE.md
} > /out/FFMPEG-SOURCE.txt
