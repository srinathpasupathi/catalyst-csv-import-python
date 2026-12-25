import csv
import io
import random

import pytest

from csv_records import MAX_RECORD_BYTES, BadFile, parse, read_records


def records(data, chunk_bytes=1024, **kwargs):
    return list(read_records(lambda a, b: data[a:b], len(data), chunk_bytes=chunk_bytes, **kwargs))


def test_records_match_the_csv_module_for_any_chunk_size():
    rng = random.Random(7)
    alphabet = ['a', 'é', '漢', '"', '""', ',', '\n', '\r\n', ' ', '1']
    checked = 0
    for _ in range(3000):
        text = ''.join(rng.choice(alphabet) for _ in range(rng.randint(1, 25)))
        data = text.encode()
        try:
            found = records(data, chunk_bytes=rng.randint(1, 9))
        except BadFile:
            continue
        assert b''.join(r.data for r in found) == data
        ours = [row for row in (parse(r.data) for r in found) if row]
        assert ours == [row for row in csv.reader(io.StringIO(text, newline='')) if row], repr(text)
        checked += 1
    assert checked > 1000


def test_every_record_end_is_a_place_to_resume():
    data = 'id,name\n1,"two\nlines"\n2,漢字\n3,last'.encode()
    whole = records(data)
    assert [r.line for r in whole] == [1, 2, 4, 5]
    for i, record in enumerate(whole):
        assert records(data, offset=record.end, line=record.next_line) == whole[i + 1:]


def test_a_missing_closing_quote_is_reported_with_its_line():
    with pytest.raises(BadFile, match='line 2'):
        records(b'a,b\n1,"x\n2,y\n')
    with pytest.raises(BadFile, match='line 2'):
        records(b'a,b\n1,"x\n' + b'2,y\n' * MAX_RECORD_BYTES)


def test_an_endless_line_does_not_fill_the_memory():
    with pytest.raises(BadFile, match='too long'):
        records(b'x' * (MAX_RECORD_BYTES * 3))


def test_bad_encoding():
    with pytest.raises(ValueError, match='UTF-8'):
        parse(b'1,\xff\xfe\n')
