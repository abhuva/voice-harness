"""Use the private Office PC task service from an authenticated Monitor."""

import json
import re
from urllib.parse import urlsplit

import requests

from .contracts import VoiceError
from .hannah_tasks import BUCKETS
from .hannah_tasks_http import OPERATOR_PATH, TOKEN


SNAPSHOT_LIMIT = 4 * 1024 * 1024


class HannahTasksRemote:
    def __init__(self, config):
        if not isinstance(config, dict) or set(config) != {"origin", "token"}:
            raise VoiceError("Configure the Hannah Tasks Office PC origin and operator token.")
        address, token = config["origin"], config["token"]
        if not isinstance(address, str) or not isinstance(token, str) or not TOKEN.fullmatch(token):
            raise VoiceError("Configure the Hannah Tasks Office PC origin and operator token.")
        try:
            origin = urlsplit(address)
            host = origin.hostname or ""
            if (origin.scheme != "https" or not re.fullmatch(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+\.ts\.net", host)
                    or origin.netloc != f"{host}:{origin.port}" or origin.port in (None, 443, 0)
                    or origin.path not in ("", "/") or origin.query or origin.fragment):
                raise ValueError
        except ValueError:
            raise VoiceError("Use the private Office PC Tailscale HTTPS address and port for Hannah Tasks.") from None
        self.endpoint = f"https://{origin.netloc}{OPERATOR_PATH}"
        self.token = token

    @classmethod
    def configured(cls, path, local):
        try:
            with path.open("rb") as stream:
                body = stream.read(4097)
        except FileNotFoundError:
            return local
        except OSError:
            raise VoiceError("Could not read the Hannah Tasks Office PC configuration.") from None
        try:
            if len(body) > 4096:
                raise ValueError
            return cls(json.loads(body))
        except (ValueError, RecursionError):
            raise VoiceError("Invalid Hannah Tasks Office PC configuration.") from None

    def snapshot(self):
        result = self.request()
        groups = result.get("groups")
        if (not isinstance(groups, dict) or set(groups) != set(BUCKETS)
                or any(not isinstance(value, list) for value in groups.values())):
            raise VoiceError("Office PC returned an invalid Hannah Tasks snapshot.")
        return {"groups": {name: groups[name] for name in BUCKETS}}

    def change(self, data, *, source):
        if source != "Marc" or not isinstance(data, dict):
            raise VoiceError("Send a Monitor task request.")
        return self.request(data)

    def request(self, data=None):
        try:
            with requests.Session() as session:
                session.trust_env = False
                with session.request("GET" if data is None else "POST", self.endpoint, json=data,
                                     headers={"Authorization": "Bearer " + self.token},
                                     timeout=(3, 5), allow_redirects=False, stream=True) as response:
                    if response.status_code == 401:
                        raise VoiceError("Office PC rejected the Hannah Tasks operator token.")
                    if response.status_code not in (200, 409):
                        raise VoiceError("Office PC Hannah Tasks is unavailable.")
                    body = bytearray()
                    for chunk in response.iter_content(16_384):
                        body.extend(chunk)
                        if len(body) > SNAPSHOT_LIMIT:
                            raise ValueError
                    result = json.loads(body)
                    if not isinstance(result, dict):
                        raise ValueError
                    if response.status_code == 409:
                        raise VoiceError(result.get("error") or "Office PC rejected the task change.")
                    return result
        except (requests.RequestException, ValueError, RecursionError):
            if data is not None:
                raise VoiceError("Office PC could not confirm the change. Refresh Hannah Tasks before retrying.") from None
            raise VoiceError("Could not read Hannah Tasks from Office PC. Check the Tailnet connection.") from None
