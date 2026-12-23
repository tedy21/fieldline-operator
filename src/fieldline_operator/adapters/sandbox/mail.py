"""A mail service that only writes to a local file. It has no network code at all."""

import json
from pathlib import Path

from fieldline_operator.ports.mail import NotSentError, OutgoingMessage

SANDBOX_SUFFIX = ".sim.test"


class SandboxMail:
    """Deliberately does not remove duplicates, so a double send would show in the file."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def send(self, message: OutgoingMessage) -> str:
        if not message.recipient.endswith(SANDBOX_SUFFIX):
            raise NotSentError("the sandbox refuses real addresses")
        reference = f"sandbox-{len(self.sent()) + 1}"
        record = {
            "reference": reference,
            "key": message.idempotency_key,
            "recipient": message.recipient,
            "body": message.body,
        }
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        return reference

    def find_sent(self, idempotency_key: str) -> str | None:
        return next((m["reference"] for m in self.sent() if m["key"] == idempotency_key), None)

    def sent(self) -> list[dict[str, str]]:
        if not self._path.exists():
            return []
        lines = self._path.read_text(encoding="utf-8").splitlines()
        return [json.loads(line) for line in lines]
