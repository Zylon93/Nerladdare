"""Fire-and-forget notification (e.g. a Homey webhook) when a job finishes."""
from __future__ import annotations

import logging
import threading
import urllib.parse
import urllib.request

log = logging.getLogger("nedladdare.notify")

TEXT = {"klar": "Klar", "fel": "Misslyckades"}


def build_notify_url(template: str, event: str, title: str) -> str:
    text = f"{TEXT.get(event, event)}: {title}"
    if "{text}" in template or "{event}" in template or "{title}" in template:
        q = urllib.parse.quote
        return (template.replace("{text}", q(text, safe=""))
                .replace("{event}", q(event, safe="")).replace("{title}", q(title, safe="")))
    parts = urllib.parse.urlsplit(template)
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    query += [("tag", text), ("event", event)]
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))


def send(template: str, event: str, title: str, timeout: float = 10) -> None:
    if not template:
        return
    url = build_notify_url(template, event, title)

    def run() -> None:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Nedladdare"})
            urllib.request.urlopen(req, timeout=timeout).close()
        except Exception as e:  # never let a notification break anything
            log.warning("notis misslyckades: %s", e)
    threading.Thread(target=run, name="notify", daemon=True).start()
