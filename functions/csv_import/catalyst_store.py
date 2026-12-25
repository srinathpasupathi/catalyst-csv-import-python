"""The only file that uses the Catalyst SDK. Every ZCQL string is built here."""
import hashlib
import re

import requests
from zcatalyst_sdk.exceptions import CatalystAPIError, CatalystError

from errors import Duplicate, Refused, SourceChanged, StoreError, Unavailable
from importer import RUNNING, State

CUSTOMERS = 'Customers'
STEPS = 'CsvImportSteps'
REPORT_PREFIX = 'import-reports/'
# A part with no rejected rows still needs a body, because the SDK does not upload empty objects.
_EMPTY_PART = b'\n'


def _call(function, *args, **kwargs):
    """Run one SDK call and translate its errors.

    Messages of network errors are dropped on purpose: they can contain a signed Stratus URL.
    """
    try:
        return function(*args, **kwargs)
    except requests.exceptions.RequestException as err:
        raise Unavailable(f'network error ({type(err).__name__})') from None
    except CatalystAPIError as err:
        status, reason = err.status_code, f'{err.code}: {err.message}'[:200]
        if err.code == 'DUPLICATE_VALUE' or status == 409:
            raise Duplicate(reason) from None
        if status is None or status == 429 or status >= 500:
            raise Unavailable(reason) from None
        if status in (401, 403, 404):
            raise StoreError(reason) from None
        raise Refused(reason) from None
    except CatalystError as err:
        raise StoreError(f'{err.code}: {err.message}'[:200]) from None


def _text(value):
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', value):
        raise ValueError('Unsafe value for ZCQL')
    return f"'{value}'"


class Store:
    def __init__(self, app):
        self._customers = app.datastore().table(CUSTOMERS)
        self._steps = app.datastore().table(STEPS)
        self._zcql = app.zcql()

    def _query(self, table, zcql):
        return [row[table] for row in _call(self._zcql.execute_query, zcql) or []]

    # Customers

    def insert_customers(self, rows):
        inserted = _call(self._customers.insert_rows, rows)
        if len(inserted or []) != len(rows):
            raise Unavailable('Data Store returned a different number of rows')

    def find_import_refs(self, customer_ids):
        """Return {customer_id: import_ref} for the ids that are in the table."""
        found = {}
        for start in range(0, len(customer_ids), 50):
            ids = ', '.join(_text(i) for i in customer_ids[start:start + 50])
            for row in self._query(CUSTOMERS, (
                f'SELECT customer_id, import_ref FROM {CUSTOMERS} WHERE customer_id IN ({ids}) LIMIT 300'
            )):
                found[row['customer_id']] = row['import_ref'] or ''
        return found

    # Progress of each import: one row per step, and step_key is unique

    def insert_step(self, state, object_key, run_id):
        _call(self._steps.insert_row, {
            'step_key': f'{state.import_id}:{state.step}', 'import_id': state.import_id, 'step_no': state.step,
            'object_key': object_key, 'import_status': state.status, 'byte_offset': state.byte_offset,
            'next_line': state.next_line, 'imported_rows': state.imported, 'rejected_rows': state.rejected,
            'message': state.message[:255], 'run_id': run_id,
        })

    def latest_step(self, import_id):
        rows = self._query(STEPS, (
            'SELECT import_id, step_no, import_status, byte_offset, next_line, imported_rows, rejected_rows, '
            f'message FROM {STEPS} WHERE import_id = {_text(import_id)} ORDER BY step_no DESC LIMIT 1'
        ))
        return _state(rows[0]) if rows else None

    def step_run_id(self, import_id, step):
        """Which run saved this step, or None."""
        rows = self._query(STEPS, (
            f'SELECT run_id FROM {STEPS} WHERE import_id = {_text(import_id)} AND step_no = {int(step)} LIMIT 1'
        ))
        return rows[0]['run_id'] if rows else None

    def saved_parts(self, import_id):
        """Return [(step, run_id)] in order. A SELECT returns at most 300 rows, so this pages."""
        found, last = [], 0
        while True:
            rows = self._query(STEPS, (
                f'SELECT step_no, run_id FROM {STEPS} WHERE import_id = {_text(import_id)} '
                f"AND import_status = '{RUNNING}' AND step_no > {last} ORDER BY step_no ASC LIMIT 300"
            ))
            found += [(int(row['step_no']), row['run_id']) for row in rows]
            if len(rows) < 300:
                return found
            last = found[-1][0]


def _state(row):
    # Data Store returns integers as strings.
    return State(
        import_id=row['import_id'], step=int(row['step_no']), status=row['import_status'],
        byte_offset=int(row['byte_offset']), next_line=int(row['next_line']),
        imported=int(row['imported_rows']), rejected=int(row['rejected_rows']), message=row['message'] or '',
    )


class Source:
    """The CSV in Stratus, and the reports written beside it."""

    def __init__(self, app, bucket_name, key):
        if not key or len(key) > 255 or key.startswith(REPORT_PREFIX):
            raise StoreError('object_key must name a CSV in the bucket')
        self.key = key
        self._bucket = app.stratus().bucket(bucket_name)
        self._version = self._details()
        self.size = int(self._version[1])
        # The same name with the same content is the same import. New content is a new import.
        self.import_id = hashlib.sha256('\n'.join([bucket_name, key, *self._version]).encode()).hexdigest()[:32]
        self._folder = f'{REPORT_PREFIX}{self.import_id}/'
        self.report_key = self._folder + 'errors.csv'

    def _details(self):
        details = _call(self._bucket.object(self.key).get_details)
        return str(details.get('etag') or details.get('last_modified')), str(details['size'])

    def read(self, start, stop):
        data = _call(self._bucket.get_object, self.key, {'range': f'{start}-{stop - 1}'})
        if self._details() != self._version:
            raise SourceChanged('The CSV was replaced during the import')
        if len(data) != stop - start:
            raise StoreError('Stratus did not return the requested part of the file. '
                             'Upload the file with the SDK or the API, not from the console.')
        return data

    def _put(self, key, body):
        _call(self._bucket.put_object, key, body, {'overwrite': 'true', 'content_type': 'text/csv'})

    def _part_key(self, step, run_id):
        return f'{self._folder}parts/{step:06d}-{run_id}.csv'

    def write_part(self, step, run_id, body):
        self._put(self._part_key(step, run_id), body or _EMPTY_PART)

    def read_part(self, step, run_id):
        body = _call(self._bucket.get_object, self._part_key(step, run_id))
        return b'' if body == _EMPTY_PART else body

    def write_report(self, body):
        self._put(self.report_key, body)
