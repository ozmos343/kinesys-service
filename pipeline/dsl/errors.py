"""Errors for the kinetic typography DSL.

A DSL error always carries a source location (file, line, column) and
prints as one clean line -- never a bare traceback.
"""


class DSLError(Exception):
    """A DSL error with a source location."""

    def __init__(self, message, filename=None, line=None, col=None):
        self.message = message
        self.filename = filename
        self.line = line
        self.col = col
        super().__init__(self.format())

    def format(self):
        where = ""
        if self.filename:
            where += str(self.filename)
        if self.line is not None:
            where += f":{self.line}"
            if self.col is not None:
                where += f":{self.col}"
        return f"{where}: {self.message}" if where else self.message

    def __str__(self):
        return self.format()
