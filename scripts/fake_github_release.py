#!/usr/bin/env python3
"""Serve one `.ldmp` as a repository's latest GitHub release, on loopback.

LDM-#2610. `ldm import <github-url>` (and `ldm quickstart`, which resolves a
template to the same lookup) asks GitHub's API for the latest release, picks
the `.ldmp` and its `.sha256`, downloads both and checks one against the
other. None of that was exercised by the verify scripts, because it needs the
internet and a release this suite does not own. `LDM_GITHUB_API_URL` (part 1
of LDM-#2610) points the lookup at a loopback server instead; this is that
server.

It answers exactly three paths and 404s everything else, so an unexpected
request is visible rather than silently satisfied:

    /repos/<owner>/<repo>/releases/latest
    /assets/<name>.ldmp
    /assets/<name>.ldmp.sha256

The chosen port is written to `--port-file` once the socket is listening, so
the caller never races the bind, and every request line is appended to
`--log` so the caller can assert the lookup really came here.

Usage:
    fake_github_release.py <file.ldmp> <owner/repo> --port-file F --log L
"""

from __future__ import annotations

import argparse
import functools
import hashlib
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def make_handler(package: Path, repo: str, log: Path):
    name = package.name
    size = package.stat().st_size
    # `ldm package` writes '<digest>  <filename>' (LDM-#2159); serve the same.
    # Hashed on first request, not here: hashing a stateful package before the
    # port file was written took longer than the suite's wait on a busy Mac,
    # which then reported the server as not started. The length is fixed, so
    # the release listing can give it without hashing.
    sha_size = 64 + 2 + len(name.encode()) + 1

    @functools.cache
    def sha_body() -> bytes:
        return f"{_sha256(package)}  {name}\n".encode()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def _send(self, body: bytes, content_type: str) -> None:
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            with log.open("a", encoding="utf-8") as handle:
                handle.write(f"GET {self.path}\n")
            host = self.headers.get("Host", "127.0.0.1")
            if self.path == f"/repos/{repo}/releases/latest":
                release = {
                    "tag_name": "v0.0.0-ldm-verify",
                    "assets": [
                        {
                            "name": name,
                            "size": size,
                            "url": f"http://{host}/assets/{name}",
                            "browser_download_url": f"http://{host}/assets/{name}",
                        },
                        {
                            "name": f"{name}.sha256",
                            "size": sha_size,
                            "url": f"http://{host}/assets/{name}.sha256",
                            "browser_download_url": f"http://{host}/assets/{name}.sha256",
                        },
                    ],
                }
                self._send(json.dumps(release).encode(), "application/json")
            elif self.path == f"/assets/{name}":
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(size))
                self.end_headers()
                with package.open("rb") as handle:
                    for chunk in iter(lambda: handle.read(1 << 20), b""):
                        self.wfile.write(chunk)
            elif self.path == f"/assets/{name}.sha256":
                self._send(sha_body(), "text/plain")
            else:
                self.send_response(404)
                self.end_headers()

    return Handler


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("package", type=Path)
    parser.add_argument("repo", help="owner/repo, as in the import URL")
    parser.add_argument("--port-file", type=Path, required=True)
    parser.add_argument("--log", type=Path, required=True)
    args = parser.parse_args(argv[1:])

    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), make_handler(args.package, args.repo, args.log)
    )
    args.log.write_text("", encoding="utf-8")
    # Written only now, after bind: the caller waits for this file.
    args.port_file.write_text(str(server.server_port), encoding="utf-8")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
