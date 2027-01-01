"""A world that runs in another process, over HTTP. `RemoteWorld(url, key).agent.call` is the
same call as `World.agent.call`, so `WorldRail` works with either."""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from http.client import HTTPConnection, HTTPException
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

from .kernel import OPS
from .types import NoAnswerError, Row, WorldError, check


class RemoteWorld:
    """`key` is an agent key for `agent.call`, or a control key for `control`."""

    def __init__(self, url: str, key: str) -> None:
        at = urlsplit(url)
        if at.scheme != "http" or not at.hostname:
            raise ValueError("The address of a world looks like http://127.0.0.1:8788")
        self._at, self._key, self.agent = (at.hostname, at.port or 80), key, self
        self.url = url

    def call(self, tool: str, args: Mapping[str, Any] | None = None) -> Row:
        if tool not in OPS:
            raise WorldError(404, "unknown_tool", "There is no such tool",
                             f"Use: {', '.join(OPS)}")  # fmt: skip
        op, rest = OPS[tool], dict(args or {})
        method, path = op.http.split(" ")
        for name in re.findall(r"\{(\w+)\}", path):
            check({name: rest.get(name)}, {name: op.args[name]}, tool)
            path = path.replace(f"{{{name}}}", quote(rest.pop(name), safe=""))
        if method == "GET":
            rest = {k: json.dumps(v) if isinstance(v, bool) else v for k, v in rest.items()
                    if v is not None}  # fmt: skip
            return self._send(method, path + ("?" + urlencode(rest) if rest else ""), None)
        return self._send(method, path, rest)

    def control(self, method: str, **args: Any) -> Row:
        return self._send("POST", f"/control/{method}", args)

    def _send(self, method: str, path: str, body: Row | None) -> Row:
        line = HTTPConnection(*self._at, timeout=60)
        try:
            line.request(method, path, None if body is None else json.dumps(body),
                         {"Authorization": f"Bearer {self._key}"})  # fmt: skip
            reply = line.getresponse()
            out: Row = json.loads(reply.read())
        except ConnectionRefusedError:  # nothing was sent, so nothing can have happened
            raise WorldError(503, "not_running", f"No world is running at {self.url}",
                             "Start one with the `up` command") from None  # fmt: skip
        except (OSError, HTTPException, ValueError) as e:
            raise NoAnswerError(504, "no_answer", "No answer came back from the world",
                                "It may have worked. Look before you try again") from e  # fmt: skip
        finally:
            line.close()
        if reply.status == 200:
            return out
        kind = NoAnswerError if reply.status >= 500 else WorldError
        said = out["error"]
        raise kind(reply.status, said["code"], said["message"], said.get("fix", ""))
