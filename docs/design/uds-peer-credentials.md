# Peer credentials for Unix-socket clients

Status: design for [pounce#334](https://github.com/lbliii/pounce/issues/334).
Exploratory. Not implemented. The web view cannot use this path, and the
embedded-mode API in [pounce#332](https://github.com/lbliii/pounce/issues/332)
is not shipped, so the scope key needs a home that both modes will share.

Companion: [chirp#1112](https://github.com/lbliii/chirp/issues/1112).

## What exists

`ServerConfig.uds` and `uds_permissions` (default `0o660`) bind a Unix
socket. `src/pounce/net/listener.py` `_bind_unix_socket` chmods the socket
file. That is file-mode access control. It is not peer identity.

Nothing in the tree calls `SO_PEERCRED`, `LOCAL_PEERCRED`, `getpeereid`,
or `LOCAL_PEERPID`. The ASGI `client` field built in
`src/pounce/asgi/_scope.py` is the TCP pair `(host, port)`. A Unix
connection has no equivalent, so `client` is empty or a placeholder and
the app cannot tell two local processes apart.

Sunwell's loopback service therefore uses a bearer token in `service.json`
for every non-browser client. Any local process that can read that file,
or that can connect to the port, is the same principal.

## What this should not pretend to solve

A native web view loads `http://127.0.0.1:<port>/...`. It does not connect
to a Unix socket. Peer credentials do not replace the launch ticket for
the window. They are for CLI, agent, and MCP clients on the same machine.

They are also not a substitute for the token when the client is a
different user, a container, or a forwarded socket. `SO_PEERCRED` reports
the uid at the other end of that socket. An SSH forward or a proxy is a
different uid or no peer cred at all.

## Proposal

After `accept` on a `AF_UNIX` listener only, read the peer and attach:

```text
scope["extensions"]["pounce.peer"] = {
    "uid": int,
    "gid": int,
    "pid": int | None,
}
```

Absent on TCP, including loopback. Do not overload `scope["client"]`.
ASGI clients are `(host, port)` and some middleware compares that shape.

| Platform | Call | pid |
| --- | --- | --- |
| Linux | `SO_PEERCRED` (`ucred`: pid, uid, gid) | yes |
| macOS | `getpeereid` for uid/gid, `LOCAL_PEERPID` via `getsockopt(SOL_LOCAL)` for pid | pid when the kernel provides it |
| other | extension key absent, documented | |

Read once, at accept, and store it on the connection. Do not call
`getsockopt` from the application on a socket Pounce still owns.

Optional `ServerConfig.uds_allowed_uids: frozenset[int] | None`. `None`
means the socket file mode is the only check, which is today's behavior.
A non-empty set closes the connection before the ASGI app runs when the
uid is outside the set. That is defense in depth on top of `0o660`, not
a replacement for it. Default stays `None` so current Unix listeners do
not change.

The same accept path has to feed `Server` and the future embedded server
from #332. Put the read next to `_bind_unix_socket`, not inside the
worker, so a second server class cannot forget it.

## Tests

- macOS and Linux: a client connecting to the test socket sees its own
  uid in the extension. Skip with a documented marker when the platform
  has no peer-cred API.
- pid is an `int` or `None`, never a guess.
- A TCP request on the same test does not have `pounce.peer`.
- `uds_allowed_uids` that excludes the current uid is rejected before the
  app is called. Where the test cannot change uid, skip rather than fake
  a uid.
- A benchmark note, not a gate: the TCP accept path does not call
  `getsockopt`.

## Chirp's use, later

Chirp's attach-or-start design can treat "peer uid equals the service
uid" as enough to mint a `cli` client with no token file. That mapping
is Chirp's. Pounce only reports the ids. Sunwell can drop the bearer
token for its CLI after that exists. It cannot drop the token for the
web view.

## Not in this issue

HTTP/1.1 keep-alive bugs [pounce#330](https://github.com/lbliii/pounce/issues/330)
and [pounce#331](https://github.com/lbliii/pounce/issues/331) are a
separate change in the async body reader. They do not affect the peer
extension.
