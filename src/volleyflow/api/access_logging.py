"""Redacts sensitive request targets before Uvicorn formats its access logs."""

import logging
import re

_ACCESS_LOG_FORMAT = '%s - "%s %s HTTP/%s" %d'
_REDACTED = "[redacted]"


class AccessLogFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        # Uvicorn passes the request target as the third access-log argument.
        args = record.args
        if type(args) is not tuple or len(args) != 5:
            args = ("-", "-", None, "-", 0)
        client, method, target, version, status = args
        if (
            type(client) is str
            and type(method) is str
            and type(target) is str
            and type(version) is str
            and type(status) is int
        ):
            path, query_separator, _ = target.partition("?")
            path = re.sub(r"(/invites/)[^/]+", r"\1[redacted]", path)
            path = re.sub(r"(/reports/)[^/]+(?=/image(?:/|$))", r"\1[redacted]", path)
            # Queries can contain invite links, LIFF state, or local sign-in names.
            if query_separator:
                path += "?[redacted]"
        else:
            path = _REDACTED
            client = client if type(client) is str else "-"
            method = method if type(method) is str else "-"
            version = version if type(version) is str else "-"
            status = status if type(status) is int else 0
        record.msg = _ACCESS_LOG_FORMAT
        record.args = (client, method, path, version, status)
        return True
