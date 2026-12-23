#!/bin/sh
# Keep yt-dlp fresh: sites change all the time and old versions stop working.
# Updates run in the background so the app starts right away even if the internet is slow or down.
update() {
  echo "[nedladdare] uppdaterar yt-dlp..."
  if pip install --no-cache-dir -q --timeout 20 --retries 2 -U "yt-dlp[default]"; then
    echo "[nedladdare] yt-dlp $(yt-dlp --version)"
  else
    echo "[nedladdare] uppdatering misslyckades, kör vidare med nuvarande version"
  fi
}
( update; while sleep 86400; do update; done ) &
exec python -m app.server
