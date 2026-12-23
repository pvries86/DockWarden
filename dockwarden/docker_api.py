"""Small Docker API client. Read-only, except for running fixed commands inside a container: 'df' and two that list Kopia backups."""
import http.client, json, socket, struct, urllib.parse
from . import config


class ApiError(Exception):
    def __init__(self, status, text):
        super().__init__(f"Docker API returned {status}: {text[:150]}")
        self.status = status


class _Unix(http.client.HTTPConnection):
    def __init__(self, path, timeout):
        super().__init__("localhost", timeout=timeout)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


def _connect(server, timeout):
    address = config.SERVERS[server]
    if address.startswith("unix://"):
        return _Unix(address[7:], timeout)
    u = urllib.parse.urlsplit(address)
    return http.client.HTTPConnection(u.hostname, u.port or 2375, timeout=timeout)


def _request(server, method, path, params=None, body=None, timeout=60):
    c = _connect(server, timeout)
    try:
        c.request(method, path + ("?" + urllib.parse.urlencode(params) if params else ""),
                  json.dumps(body) if body is not None else None,
                  {"Content-Type": "application/json"} if body is not None else {})
        r = c.getresponse()
        if r.status >= 400:
            raise ApiError(r.status, r.read().decode(errors="replace"))
        return c, r
    except BaseException:
        c.close()
        raise


def _json(*a, **kw):
    c, r = _request(*a, **kw)
    try:
        return json.loads(r.read() or b"null")
    finally:
        c.close()


def containers(server, running_only=False):
    return [c["Id"] for c in _json(server, "GET", "/containers/json", {"all": 0 if running_only else 1})]


def listing(server):
    """[(id, name, image, state)]"""
    return [(c["Id"], c["Names"][0].lstrip("/"), c["Image"], c["State"]) for c in _json(server, "GET", "/containers/json", {"all": 1}) if c.get("Names")]


def inspect(server, cid):
    return _json(server, "GET", f"/containers/{urllib.parse.quote(cid, safe='')}/json")


def _exactly(r, n):
    parts = []
    while n:
        b = r.read(n)
        if not b:
            break
        parts.append(b)
        n -= len(b)
    return b"".join(parts)


def _chunks(r, tty):
    """Yields (stream, bytes). Without a tty, Docker wraps stdout and stderr in frames with an 8-byte header."""
    if tty:
        while b := r.read(65536):
            yield 1, b
        return
    while True:
        head = _exactly(r, 8)
        if len(head) < 8:
            return
        yield head[0], _exactly(r, struct.unpack(">I", head[4:])[0])


def log_lines(server, cid, tty, since=None, until=None, tail=None):
    """Yields lines as 'timestamp text'."""
    p = {"stdout": 1, "stderr": 1, "timestamps": 1}
    if since:
        p["since"] = int(since)
    if until:
        p["until"] = int(until)
    if tail:
        p["tail"] = tail
    c, r = _request(server, "GET", f"/containers/{cid}/logs", p, timeout=180)
    rest = {}
    try:
        for stream, chunk in _chunks(r, tty):
            *whole, rest[stream] = (rest.get(stream, b"") + chunk).split(b"\n")
            for line in whole:
                yield line.decode(errors="replace").rstrip("\r")
        for line in rest.values():
            if line:
                yield line.decode(errors="replace").rstrip("\r")
    finally:
        c.close()


def events(server, since):
    """Runs until the connection drops or has been silent for an hour; the caller then reconnects."""
    filters = {"type": ["container"], "event": ["start", "die", "kill", "oom", "health_status"]}
    c, r = _request(server, "GET", "/events", {"since": since, "filters": json.dumps(filters)}, timeout=3600)
    try:
        while line := r.readline():
            if line.strip():
                yield json.loads(line)
    finally:
        c.close()


def run(server, cid, command, timeout=60):
    """Runs a command in a container and returns its output, without error messages."""
    x = _json(server, "POST", f"/containers/{cid}/exec", body={"AttachStdout": True, "Cmd": command})
    c, r = _request(server, "POST", f"/exec/{x['Id']}/start", body={"Detach": False, "Tty": False}, timeout=timeout)
    try:
        out = b"".join(b for _, b in _chunks(r, False)).decode(errors="replace")
    finally:
        c.close()
    if code := _json(server, "GET", f"/exec/{x['Id']}/json").get("ExitCode"):
        raise RuntimeError(f"{command[0]} stopped with code {code}")
    return out


def _df(server, cid):
    out = run(server, cid, ["df", "-P", "/"])
    return int(out.strip().splitlines()[-1].split()[4].rstrip("%"))


def disk_percent(server):
    """How full the disk below Docker is. The API does not tell, so this uses the first running container
    that has 'df', starting with our own container if it runs on this server."""
    me = socket.gethostname()
    for cid in sorted(containers(server, running_only=True), key=lambda i: not i.startswith(me)):
        try:
            return _df(server, cid)
        except (ApiError, RuntimeError, ValueError, IndexError):
            continue  # no df in this image
    raise RuntimeError("no running container with df")
