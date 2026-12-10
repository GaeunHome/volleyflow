import logging

import pytest
from uvicorn.logging import AccessFormatter

from volleyflow.api.access_logging import AccessLogFilter


class _Unprintable:
    def __str__(self) -> str:
        raise RuntimeError("unexpected log argument")


@pytest.mark.parametrize(
    "args",
    [
        ("127.0.0.1:9000", "GET", _Unprintable(), "1.1", 200),
        (_Unprintable(), "GET", "/fictional-target", "1.1", 200),
        ("127.0.0.1:9000", "GET", "/fictional-target", "1.1", _Unprintable()),
        ("/fictional-target",),
    ],
)
def test_unexpected_access_log_arguments_keep_the_record_with_full_target_redaction(
    args: tuple[object, ...],
) -> None:
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        args,
        None,
    )
    formatter = AccessFormatter("%(request_line)s", use_colors=False)

    assert AccessLogFilter().filter(record) is True

    assert record.args[2] == "[redacted]"
    assert "[redacted]" in formatter.format(record)
    assert "fictional-target" not in record.getMessage()
