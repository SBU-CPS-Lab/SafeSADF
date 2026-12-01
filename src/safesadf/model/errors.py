"""The error raised for a malformed input.

Every message says which file was read and which element is wrong, so that the
person who wrote the file can fix it without reading the parser
(docs/inputs.md).
"""
from __future__ import annotations


class InputError(ValueError):
    """An input file or an input data structure that breaks a rule.

    ``path`` and ``where`` are added by the parser that knows them: a data
    class raises the error with the message alone, and the parser that read
    the file attaches the file and the element with :meth:`located`.
    """

    def __init__(self, message: str, *, path: str | None = None, where: str | None = None):
        self.message = message
        self.path = path
        self.where = where
        parts = [p for p in (path, where, message) if p]
        super().__init__(": ".join(parts))

    def located(self, path: str, where: str | None = None) -> InputError:
        """The same error with a file and an element attached.

        An error that already names a file is returned unchanged.
        """
        if self.path:
            return self
        return InputError(self.message, path=path, where=where or self.where)
