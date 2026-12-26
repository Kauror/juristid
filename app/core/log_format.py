"""The process log's line format, without the DETAIL field of a database error.

The error's own line names the table and the rule, which is what somebody reading the log
needs.
"""

from __future__ import annotations

import logging
import re

#: From DETAIL to the next field of the message, the next traceback of a chain, or the end.
#: The quoted row may hold line breaks and empty lines of its own.
_DETAIL = re.compile(
    r"DETAIL:  .*?(?=\n(?:HINT|CONTEXT|QUERY|LINE \d+):|"
    r"\n\n(?:The above exception was|During handling of the above)|\Z)",
    re.DOTALL,
)


class WithoutRowsFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        return _DETAIL.sub("DETAIL:  (left out)", super().format(record))
