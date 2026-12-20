import io
import json
import logging

from sentinel_common.logging import configure_logging


def test_one_json_object_per_line_with_extras() -> None:
    root = logging.getLogger()
    previous = root.handlers[:], root.level
    stream = io.StringIO()
    try:
        configure_logging("svc", "INFO", stream)
        logging.getLogger("t").info("hello %s", "there", extra={"event_id": "abc"})
    finally:
        root.handlers[:], root.level = previous
    entry = json.loads(stream.getvalue())
    assert entry["ts"].endswith("Z")
    assert (entry["level"], entry["service"], entry["msg"]) == ("INFO", "svc", "hello there")
    assert entry["event_id"] == "abc"
