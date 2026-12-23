"""Small persistent settings store (<outdir>/.settings.json)."""
from __future__ import annotations

import json
import os
import threading
import urllib.parse

DEFAULTS = {"notify_url": "", "cleanup_days": 0}


class Settings:
    def __init__(self, outdir: str, default_notify_url: str = ""):
        self.path = os.path.join(outdir, ".settings.json")
        self._lock = threading.Lock()
        self._data = dict(DEFAULTS)
        self._data.update(self._validate({"notify_url": default_notify_url}, strict=False))
        try:
            with open(self.path, encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                self._data.update(self._validate(raw, strict=False))
        except (OSError, ValueError):
            pass

    @staticmethod
    def _validate(d: dict, strict: bool = True) -> dict:
        out = {}
        if "notify_url" in d:
            url = str(d["notify_url"] or "").strip()
            if url and urllib.parse.urlsplit(url).scheme not in ("http", "https"):
                if strict:
                    raise ValueError("Notisadressen måste börja med http:// eller https://")
                url = ""
            out["notify_url"] = url
        if "cleanup_days" in d:
            try:
                days = int(d["cleanup_days"])
            except (TypeError, ValueError):
                if strict:
                    raise ValueError("Antal dagar måste vara ett heltal")
                days = 0
            if not 0 <= days <= 3650:
                if strict:
                    raise ValueError("Antal dagar måste vara mellan 0 och 3650")
                days = 0
            out["cleanup_days"] = days
        return out

    def get(self) -> dict:
        with self._lock:
            return dict(self._data)

    def update(self, changes: dict) -> dict:
        clean = self._validate(changes)
        with self._lock:
            self._data.update(clean)
            data = dict(self._data)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False)
            os.replace(tmp, self.path)
        return data
