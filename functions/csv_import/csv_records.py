"""Reads a large CSV in pieces and knows the exact byte where each record ends.

The csv module cannot say how many bytes it has used, and an import needs that to resume.
So this file finds where records end, and the csv module still does the parsing.
"""
import csv
import io
from collections import namedtuple

CHUNK_BYTES = 1024 * 1024
MAX_RECORD_BYTES = 64 * 1024

# data: the record's bytes. line: where it starts, counting from 1.
# end and next_line: where the next record starts.
Record = namedtuple('Record', 'data line end next_line')

_START, _PLAIN, _QUOTED, _QUOTE_SEEN = range(4)
_QUOTE, _COMMA = ord('"'), ord(',')


class BadFile(Exception):
    """The file cannot be imported as it is. Trying again will not help."""


def read_records(read_range, size, offset=0, line=1, chunk_bytes=CHUNK_BYTES):
    """Yield records from `offset`, which must be the start of a record.

    read_range(start, stop) returns the bytes from start up to, not including, stop.
    """
    pending, first_line, state = bytearray(), line, _START
    for part in _lines(read_range, size, offset, chunk_bytes, line):
        pending += part
        offset += len(part)
        line += 1
        # A newline byte or a quote byte is never part of a longer UTF-8 character.
        state = _scan(part, state)
        if state == _QUOTED:
            if len(pending) > MAX_RECORD_BYTES:
                raise BadFile(f'The record on line {first_line} is too long. Is a closing quote missing?')
            continue
        yield Record(bytes(pending), first_line, offset, line)
        pending, first_line, state = bytearray(), line, _START
    if pending:
        raise BadFile(f'The quote opened on line {first_line} is never closed.')


def _lines(read_range, size, offset, chunk_bytes, line):
    rest = b''
    while offset < size:
        stop = min(offset + chunk_bytes, size)
        parts = (rest + read_range(offset, stop)).split(b'\n')
        offset = stop
        rest = parts.pop()
        for part in parts:
            yield part + b'\n'
            line += 1
        if len(rest) > MAX_RECORD_BYTES:
            raise BadFile(f'Line {line} is too long.')
    if rest:
        yield rest


def _scan(data, state):
    """Follow the csv module's rules: a quote only opens a field at the start of that field."""
    if _QUOTE not in data:
        return _QUOTED if state == _QUOTED else _START
    for byte in data:
        if state == _QUOTED:
            if byte == _QUOTE:
                state = _QUOTE_SEEN
        elif byte == _COMMA:
            state = _START
        elif byte == _QUOTE and state in (_START, _QUOTE_SEEN):
            state = _QUOTED
        else:
            state = _PLAIN
    return state


def parse(data):
    """Turn one record into a list of values. Raises ValueError with a readable reason."""
    try:
        text = data.decode('utf-8')
    except UnicodeDecodeError:
        raise ValueError('is not valid UTF-8') from None
    try:
        rows = list(csv.reader(io.StringIO(text.rstrip('\r\n'), newline='')))
    except csv.Error:
        raise ValueError('is not valid CSV') from None
    if len(rows) > 1:
        raise ValueError('is not valid CSV')
    return rows[0] if rows else []
