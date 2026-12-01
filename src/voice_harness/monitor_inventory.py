"""Optional tailnet-wide inventory read using an explicitly supplied credential."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from time import monotonic
from urllib.parse import quote

import requests


class TailnetInventory:
    def __init__(self):
        self.tailnet = os.environ.get("VOICE_HARNESS_TAILNET", "")
        self.token = os.environ.get("VOICE_HARNESS_TAILNET_TOKEN", "")
        self.enabled = bool(self.tailnet and self.token)
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="monitor-inventory")
        self.pending = None
        self.nodes = ()
        self.error = ""
        self.next_read = 0

    def poll(self):
        if self.pending is not None and self.pending.done():
            try:
                self.nodes = self.pending.result()
            except (OSError, ValueError, TypeError, KeyError, requests.RequestException):
                self.error = "Tailnet inventory is temporarily unavailable."
            else:
                self.error = ""
            self.pending = None
        if self.enabled and self.pending is None and monotonic() >= self.next_read:
            self.pending = self.executor.submit(self._read)
            self.next_read = monotonic() + 60
        return self.nodes

    def _read(self):
        url = f"https://api.tailscale.com/api/v2/tailnet/{quote(self.tailnet, safe='')}/devices"
        with requests.get(url, params={"fields": "all"}, headers={"Authorization": f"Bearer {self.token}"},
                          timeout=5, allow_redirects=False, stream=True) as response:
            if response.status_code != 200:
                raise ValueError("Inventory request failed.")
            body = bytearray()
            for block in response.iter_content(16384):
                body.extend(block)
                if len(body) > 4 * 1024 * 1024:
                    raise ValueError("Inventory response is too large.")
        return tuple({"HostName": row.get("hostname") or row["name"], "DNSName": row["name"],
                      "TailscaleIPs": row["addresses"], "LastSeen": row.get("lastSeen")}
                     for row in json.loads(body)["devices"])

    def close(self):
        self.executor.shutdown(wait=False, cancel_futures=True)
