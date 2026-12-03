import json
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from core import DomainError, json_text


class DeviceUnavailable(Exception):
    pass


class DeviceClient:
    def __init__(self, base_url, timeout=3):
        parsed = urlsplit(base_url)
        if (parsed.scheme, parsed.hostname) != ('http', '127.0.0.1') or parsed.port is None:
            raise ValueError('device address must be an HTTP loopback URL with a port')
        if parsed.username or parsed.path not in ('', '/') or parsed.query or parsed.fragment:
            raise ValueError('device URL must identify the service root')
        self.base_url = base_url.rstrip('/')
        self.timeout = timeout

    def _request(self, path, body=None):
        data = None if body is None else json_text(body).encode('utf-8')
        request = Request(self.base_url + path, data=data, headers={'Content-Type': 'application/json'})
        opener = build_opener(ProxyHandler({}))
        try:
            with opener.open(request, timeout=self.timeout) as response:
                result = json.load(response)
        except HTTPError as exc:
            try:
                result = json.load(exc)
            except (OSError, ValueError):
                raise DeviceUnavailable('device error not readable') from exc
            if not isinstance(result, dict) or 'error' not in result:
                raise DeviceUnavailable('device error not understood') from exc
            raise DomainError(exc.code, result['error'], result.get('message', '')) from exc
        except (OSError, URLError, ValueError) as exc:
            raise DeviceUnavailable('device outcome not available') from exc
        if not isinstance(result, dict):
            raise DeviceUnavailable('device reply is not an object')
        return result

    def _action(self, action, use):
        return self._request('/device', {'action': action, 'seat': use.seat, 'use': use.to_dict()})

    def send(self, use):
        return self._action('send', use)

    def cancel(self, use):
        return self._action('cancel', use)

    def inspect(self, use):
        return self._action('inspect', use)

    def install_recall(self, recall):
        return self._request('/device', {
            'action': 'install_recall', 'seat': recall['seat'], 'recall': recall,
        })

    def reports(self):
        result = self._request('/reports').get('reports')
        if not isinstance(result, list):
            raise DeviceUnavailable('device reports are not a list')
        return result

    def acknowledge(self, request_ids):
        self._request('/ack', {'request_ids': request_ids})
