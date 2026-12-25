"""Stand-ins for the parts of the Catalyst app object that this project uses.

They sit below catalyst_store.py, so the tests run the real queries and the real error handling.
"""
import re

import requests
from zcatalyst_sdk.exceptions import CatalystAPIError

UNIQUE = {'Customers': 'customer_id', 'CsvImportSteps': 'step_key'}


class Died(BaseException):
    """The process was killed. BaseException, so no `except Exception` can hide it."""


class FakeCatalyst:
    """All stored data. It survives when a run dies.

    atomic=True: a batch with a duplicate inserts nothing. atomic=False: the rows before the
    duplicate stay in the table. Data Store was atomic when measured, but the docs do not promise it,
    so both are tested.
    """

    def __init__(self, atomic=True):
        self.atomic = atomic
        self.tables = {'Customers': [], 'CsvImportSteps': []}
        self.objects = {}
        self.jobs = []
        self.refuse = lambda row: False

    def upload(self, key, body):
        self.objects[key] = (body, f'etag-{hash(body)}')

    def app(self, fault=None):
        return FakeApp(self, fault or (lambda n: None))

    def insert(self, table, rows):
        before = list(self.tables[table])
        column = UNIQUE[table]
        out = []
        for row in rows:
            error = None
            if any(r[column] == row[column] for r in self.tables[table]):
                error = CatalystAPIError('DUPLICATE_VALUE', 'Duplicate value', http_status_code=409)
            elif self.refuse(row):
                error = CatalystAPIError('INVALID_INPUT', 'Invalid value for full_name', http_status_code=400)
            if error:
                if self.atomic:
                    self.tables[table] = before
                raise error
            stored = {'ROWID': str(9007199254741000 + len(self.tables[table])), 'message': None}
            stored.update({k: str(v) if isinstance(v, int) else v for k, v in row.items()})
            self.tables[table].append(stored)
            out.append(dict(stored))
        return out

    def query(self, zcql):
        m = re.fullmatch(r'SELECT (.+?) FROM (\w+) WHERE (.+?)(?: ORDER BY (\w+) (ASC|DESC))? LIMIT (\d+)', zcql)
        assert m, zcql
        columns, table, where, order, direction, limit = m.groups()
        assert int(limit) <= 300
        rows = [r for r in self.tables[table] if _matches(r, where)]
        if order:
            rows.sort(key=lambda r: int(r[order]), reverse=direction == 'DESC')
        return [{table: {c: r.get(c) for c in columns.split(', ')}} for r in rows[:int(limit)]]

def _literal(value):
    if re.fullmatch(r"'[^']*'", value):
        return value[1:-1]
    assert re.fullmatch(r'\d+', value), value
    return value


def _matches(row, where):
    # `=` and IN ignore case, but a unique column does not, as measured live.
    conditions = where.split(' AND ')
    assert len(conditions) <= 5  # The documented ZCQL limit
    for condition in conditions:
        m = re.fullmatch(r'(\w+) IN \((.+)\)', condition)
        if m:
            if row[m[1]].lower() not in [_literal(v).lower() for v in m[2].split(', ')]:
                return False
            continue
        column, op, value = re.fullmatch(r'(\w+) (=|>) (.+)', condition).groups()
        if op == '=' and row[column].lower() != _literal(value).lower():
            return False
        if op == '>' and not int(row[column]) > int(value):
            return False
    return True


class FakeApp:
    """One run. fault(n) decides what happens to its nth call: None, 'before', 'after' or 'lost'."""

    def __init__(self, catalyst, fault):
        self.catalyst, self.fault = catalyst, fault
        self.calls = 0

    def do(self, work):
        kind = self.fault(self.calls)
        self.calls += 1
        if kind == 'before':
            raise Died
        try:
            return work()
        finally:
            if kind == 'after':
                raise Died
            if kind == 'lost':
                raise requests.exceptions.ReadTimeout('https://x/_signed/file?stsSignature=secret')

    def datastore(self):
        return self

    def stratus(self):
        return self

    def zcql(self):
        return self

    def job_scheduling(self):
        return self

    @property
    def job(self):
        return self

    def submit_job(self, meta):
        return self.do(lambda: self.catalyst.jobs.append(meta))

    def execute_query(self, zcql):
        return self.do(lambda: self.catalyst.query(zcql))

    def table(self, name):
        return FakeTable(self, name)

    def bucket(self, name):
        return FakeBucket(self)


class FakeTable:
    def __init__(self, app, name):
        self.app, self.name = app, name

    def insert_rows(self, rows):
        return self.app.do(lambda: self.app.catalyst.insert(self.name, rows))

    def insert_row(self, row):
        return self.insert_rows([row])[0]


class FakeBucket:
    def __init__(self, app):
        self.app = app

    def object(self, key):
        self.key = key
        return self

    def get_details(self):
        def work():
            if self.key not in self.app.catalyst.objects:
                raise CatalystAPIError('NOT_FOUND', 'No such object', http_status_code=404)
            body, etag = self.app.catalyst.objects[self.key]
            return {'key': self.key, 'size': str(len(body)), 'etag': etag}
        return self.app.do(work)

    def get_object(self, key, options=None):
        def work():
            body = self.app.catalyst.objects[key][0]
            if options:
                start, stop = map(int, options['range'].split('-'))
                return body[start:stop + 1]
            return body
        return self.app.do(work)

    def put_object(self, key, body, options):
        assert body and options['overwrite'] == 'true'
        return self.app.do(lambda: self.app.catalyst.upload(key, body))


class FakeContext:
    def __init__(self, remaining=lambda: 900_000):
        self.closed = []
        self._remaining = remaining

    def get_remaining_execution_time_ms(self):
        return str(self._remaining())

    def close_with_success(self):
        self.closed.append('success')

    def close_with_failure(self):
        self.closed.append('failure')


class FakeJob:
    def __init__(self, object_key, retries=0):
        self.object_key, self.retries = object_key, retries

    def get_job_param(self, key):
        return self.object_key if key == 'object_key' else None

    def get_job_meta_details(self):
        return {
            'job_name': 'import_customers', 'jobpool_id': '11', 'target_details': {'id': '22'},
            'job_config': {'number_of_retries': self.retries, 'retry_interval': 900},
        }
