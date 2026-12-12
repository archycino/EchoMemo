"""Shared operation errors for the CLI, service and MCP."""


class IndexErrorState(RuntimeError):
    """The local database cannot publish a trustworthy index."""


class WriteError(RuntimeError):
    """Report a write failure using the same machine-readable code across entry points."""

    def __init__(self, code: str, message: str, **details):
        super().__init__(message)
        self.code = code
        self.details = details
        self.tx_id = details.get("tx_id")
        self.current_hash = details.get("current_hash")

    def as_dict(self) -> dict:
        return {"ok": False, "code": self.code, "message": str(self), **self.details}
