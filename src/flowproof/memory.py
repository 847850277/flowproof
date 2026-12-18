"""One constrained, synthetic-only regression card per experimental namespace."""

import json
import os
import re
from pathlib import Path
from uuid import uuid4

from .checkout import CONTRACT

CARD_ID = "harbor-price-boundary-v1"
RULE = "At TTL the quote expires. Test offsets -1, 0, +1 ms and require every receipt."


class CardStore:
    def __init__(self, namespace: str):
        if not re.fullmatch(r"[a-z0-9_-]{1,64}", namespace):
            raise ValueError("Invalid experimental namespace")
        root = Path.cwd() / ".flowproof"
        if root.is_symlink():
            raise ValueError("The synthetic store cannot be a symlink")
        root.mkdir(mode=0o700, exist_ok=True)
        self.path = root / (namespace + ".json")

    @staticmethod
    def card(run_id: str) -> dict:
        if not isinstance(run_id, str) or not re.fullmatch(r"[a-f0-9]{32}", run_id):
            raise ValueError("Invalid synthetic evidence reference")
        return {
            "id": CARD_ID,
            "schema": "SHRIMP_CARD v1",
            "topic": "Harbor Checkout",
            "contract": CONTRACT,
            "rule": RULE,
            "source_run_id": run_id,
        }

    def recall(self) -> list[dict]:
        if self.path.is_symlink():
            raise ValueError("Unexpected memory file")
        if not self.path.exists():
            return []
        if not self.path.is_file() or self.path.stat().st_size > 1024:
            raise ValueError("Unexpected memory format")
        data = json.loads(self.path.read_text())
        # Reconstruct from a closed schema. Arbitrary text never reaches a model.
        if not isinstance(data, dict) or data != self.card(data.get("source_run_id")):
            raise ValueError("Invalid synthetic card")
        return [data]

    def save(self, run_id: str) -> dict:
        card = self.card(run_id)
        tmp = self.path.with_suffix(f".{uuid4().hex}.tmp")
        try:
            with tmp.open("x", encoding="utf-8") as stream:
                os.chmod(tmp, 0o600)
                json.dump(card, stream)
            tmp.replace(self.path)
        finally:
            tmp.unlink(missing_ok=True)
        return card
