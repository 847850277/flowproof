"""Stateless test clock. Each request specifies its own elapsed time in milliseconds."""

from __future__ import annotations

import json
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Literal

Variant = Literal["healthy", "boundary_bug", "unit_bug", "incomplete"]
CONTRACT = "harbor-price/v1"
DEFAULT_TTL = 90_000


@dataclass
class Checkout:
    variant: Variant
    ttl_ms: int
    origin: str = field(init=False, repr=False)
    observations: list[dict] = field(default_factory=list, init=False)

    def __post_init__(self):
        if self.variant not in ("healthy", "boundary_bug", "unit_bug", "incomplete"):
            raise ValueError("Unknown checkout fixture")
        if type(self.ttl_ms) is not int or not 2 <= self.ttl_ms <= 86_400_000:
            raise ValueError("TTL must be an integer from 2 through 86400000 ms")

    def quote(self, elapsed_ms: int) -> dict:
        if self.variant == "boundary_bug":
            valid = elapsed_ms <= self.ttl_ms
        elif self.variant == "unit_bug":
            # A seconds value was used as a millisecond duration.
            valid = elapsed_ms < self.ttl_ms // 1000
        else:
            valid = elapsed_ms < self.ttl_ms
        return {
            "elapsed_ms": elapsed_ms,
            "ttl_ms": self.ttl_ms,
            "cache": "HIT" if valid else "MISS",
            "sku": "HARBOR-001",
        }


@contextmanager
def harbor(variant: Variant = "healthy", ttl_ms: int = DEFAULT_TTL) -> Iterator[Checkout]:
    fixture = Checkout(variant, ttl_ms)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            match = re.fullmatch(r"/(clock|price)/([0-9]{1,9})", self.path)
            if not match:
                self.send_error(404)
                return
            elapsed = int(match[2])
            if match[1] == "price":
                body = fixture.quote(elapsed)
                fixture.observations.append(body)
            else:
                body = {"elapsed_ms": elapsed, "ttl_ms": ttl_ms}
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        fixture.origin = f"http://127.0.0.1:{server.server_port}"
        thread = threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True)
        thread.start()
        try:
            yield fixture
        finally:
            server.shutdown()
            thread.join()
