#!/bin/sh
# Keep yt-dlp fresh: sites change all the time and old versions stop working.
update() {
  echo "[nedladdare] uppdaterar yt-dlp..."
  pip install --no-cache-dir -q -U "yt-dlp[default]" && yt-dlp --version || echo "[nedladdare] uppdatering misslyckades, kör vidare med nuvarande version"
}
update
( while sleep 86400; do update; done ) &
exec python -m app.server
