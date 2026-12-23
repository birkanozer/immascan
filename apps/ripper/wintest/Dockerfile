# Wine with a screen, for the window and the tray icon of the Windows program (ui.sh). Never part of a release.
FROM debian:trixie-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979
RUN apt-get update && apt-get install -y --no-install-recommends \
      wine wine64 xvfb xauth xdotool imagemagick procps python3 fonts-dejavu-core fonts-liberation \
 && rm -rf /var/lib/apt/lists/*
# Wine takes the language of Windows from it
RUN apt-get update && apt-get install -y --no-install-recommends locales \
 && localedef -i tr_TR -f UTF-8 tr_TR.UTF-8 && localedef -i en_US -f UTF-8 en_US.UTF-8 \
 && rm -rf /var/lib/apt/lists/*
