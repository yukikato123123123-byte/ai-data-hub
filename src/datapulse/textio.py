"""Decoding text files, including the Shift-JIS (CP932) that Japanese business software exports."""
from __future__ import annotations

import io
import re
from pathlib import Path

import pandas as pd

# CP932 accepts many byte strings that are not Japanese, so the result must contain Japanese characters.
_JAPANESE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff\uff00-\uff60]|[\uff61-\uff9f]{2}")


def decode_text(data: bytes) -> str:
    """UTF-8 (with or without BOM) or Japanese CP932. Raises UnicodeDecodeError for anything else."""
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as utf8_error:
        try:
            text = data.decode("cp932")
        except UnicodeDecodeError:
            raise utf8_error from None
        if not _JAPANESE.search(text):
            raise utf8_error
        return text


def read_csv(source, **kwargs) -> pd.DataFrame:
    """pandas.read_csv for a path or bytes, decoded with `decode_text`."""
    data = source if isinstance(source, bytes) else Path(source).read_bytes()
    return pd.read_csv(io.StringIO(decode_text(data)), **kwargs)
