"""Fire-and-forget notification (e.g. a Homey webhook) when a job finishes."""
from __future__ import annotations

import logging
import threading
import urllib.error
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


def send_now(template: str, event: str, title: str, timeout: float = 10) -> str | None:
    """Send and wait. Returns None on success, otherwise a readable error (Swedish)."""
    url = build_notify_url(template, event, title)
    host = urllib.parse.urlsplit(url).hostname or url
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Nedladdare"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            r.read(200)
        return None
    except urllib.error.HTTPError as e:
        return f"{host} svarade med fel {e.code}"
    except urllib.error.URLError as e:
        return f"Kunde inte nå {host}: {e.reason}"
    except Exception as e:
        return f"Kunde inte nå {host}: {e}"


def send(template: str, event: str, title: str, timeout: float = 10) -> None:
    if not template:
        return

    def run() -> None:
        err = send_now(template, event, title, timeout)
        if err:
            log.warning("notis misslyckades: %s", err)
    threading.Thread(target=run, name="notify", daemon=True).start()
