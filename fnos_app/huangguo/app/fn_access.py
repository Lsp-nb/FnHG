"""Read the shared folders granted to this application by fnOS."""
from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import socket


_SOCKET = "/var/run/trim_open_gateway_apiscope.socket"
_TIMEOUT = 2
_MAX_BYTES = 1024 * 1024


def system_version():
    """Read fnOS version components, keeping unknown distinct from older releases."""
    version = os.environ.get('TRIM_SYS_VERSION', '').strip()
    split = '.'.join(os.environ.get('TRIM_SYS_VERSION_' + part, '').strip()
                     for part in ('MAJOR', 'MINOR', 'BUILD'))
    for raw in (version, split):
        match = re.fullmatch(r'(?:fnOS\s*)?v?([0-9]{1,5})\.([0-9]{1,5})\.([0-9]{1,8})(?:[-+ ].*)?', raw, re.I)
        if match:
            return tuple(map(int, match.groups()))
    return None


class _Gateway(http.client.HTTPConnection):
    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(_SOCKET)


def folder_path(value):
    """Never interpret a relative, root, or traversal path as a grant."""
    if not isinstance(value, str) or not value or any(ord(c) < 32 for c in value):
        raise ValueError("Invalid shared folder")
    path = Path(value)
    if (not path.is_absolute() or path.parent == path or '..' in path.parts
            or value.startswith('//') or len(value.encode('utf-8')) > 4096):
        raise ValueError("Invalid shared folder")
    return path


def shared_folders():
    """Return an authoritative list (possibly empty), or None if unavailable."""
    token = os.environ.get('TRIM_API_TOKEN')
    if not token or not hasattr(socket, 'AF_UNIX'):
        return None
    req_id = secrets.token_hex(12)
    body = json.dumps({
        'reqId': req_id, 'appName': 'huangguo',
        'req': 'trim.file.getSharedAccessibleFolders', 'data': {},
    }).encode('utf-8')
    try:
        with closing(_Gateway('localhost', timeout=_TIMEOUT)) as conn:
            conn.request('POST', '/api/v1/trimapp', body, {
                'Content-Type': 'application/json',
                'Authorization': 'Bearer ' + token,
            })
            with conn.getresponse() as response:
                if response.status != 200:
                    return None
                raw = response.read(_MAX_BYTES + 1)
                if len(raw) > _MAX_BYTES or response.length:
                    return None
        result = json.loads(raw.decode('utf-8'))
        if (not isinstance(result, dict) or type(result.get('code')) is not int
                or result['code'] != 0 or result.get('reqId', req_id) != req_id):
            return None
        data = result.get('data')
        if not isinstance(data, dict) or not isinstance(data.get('paths'), list):
            return None
        return list(dict.fromkeys(folder_path(p) for p in data['paths']))
    except (http.client.HTTPException, OSError, ValueError, RecursionError):
        # Neither the system response nor errors involving headers belong in logs.
        return None
