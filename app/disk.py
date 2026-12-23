"""Detect when the download folder is not on its own disk (e.g. the USB disk is not mounted).

Inside the container /etc/hostname is a file Docker keeps on the server's system disk. If the
downloads folder reports the same device, the USB disk was not mounted when the stack started and
Docker silently created an empty folder on the system disk instead.
"""
from __future__ import annotations

import os
from typing import Callable

MISSING = ("USB-disken saknas – nedladdningarna skulle hamna på systemdisken. "
           "Koppla in disken och starta om stacken i Dockhand.")


def disk_problem(path: str, require_separate: bool, reference: str = "/etc/hostname",
                 stat: Callable = os.stat) -> str | None:
    if not require_separate:
        return None
    try:
        if stat(path).st_dev == stat(reference).st_dev:
            return MISSING
    except OSError:
        return MISSING
    return None
