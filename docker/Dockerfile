FROM python:3.12-slim

# ffmpeg: merge video+audio and convert to mp3
# deno: JavaScript runtime that yt-dlp needs for YouTube
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg ca-certificates \
 && rm -rf /var/lib/apt/lists/*
COPY --from=denoland/deno:bin /deno /usr/local/bin/deno

RUN pip install --no-cache-dir "yt-dlp[default]"

WORKDIR /srv
COPY app/ /srv/app/
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

ENV PORT=8089 DOWNLOAD_DIR=/downloads PYTHONUNBUFFERED=1
EXPOSE 8089
VOLUME ["/downloads"]
HEALTHCHECK --interval=60s --timeout=5s --start-period=60s CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/api/qualities' % os.environ.get('PORT','8089'))" || exit 1
ENTRYPOINT ["/entrypoint.sh"]
