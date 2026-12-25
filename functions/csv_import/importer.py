"""The import itself. It knows nothing about the Catalyst SDK.

Data Store has no transactions, so a run can stop between writing rows and saving its
position, and two runs of the same import can overlap. That is safe because of three rules:

1. customer_id is a unique column, so a second insert of the same row fails.
2. Every row stores import_ref, "<import id>:<line>". When an insert fails, the importer reads
   the rows back. The same import_ref means "this run or an earlier one already wrote it".
   Any other value means the customer_id belongs to somebody else.
3. A position is saved by inserting a row with a unique "<import id>:<step>". If two runs reach
   the same step, one insert fails, and that run stops.
"""
import csv
import io
import time
from dataclasses import dataclass, replace

from csv_records import BadFile, parse, read_records
from errors import Duplicate, Overtaken, Refused, StoreError, Unavailable
from rules import COLUMNS, validate

BATCH_ROWS = 100
SEGMENT_ROWS = 2000
STOP_BEFORE_MS = 120_000
MAX_REJECTED = 10_000
ATTEMPTS = 5

RUNNING, DONE, FAILED, MORE = 'RUNNING', 'DONE', 'FAILED', 'MORE'


@dataclass(frozen=True)
class State:
    """One row of the CsvImportSteps table."""
    import_id: str
    step: int = 0
    status: str = RUNNING
    byte_offset: int = 0
    next_line: int = 1
    imported: int = 0
    rejected: int = 0
    message: str = ''


def run(store, source, run_id, remaining_ms, sleep=time.sleep,
        batch_rows=BATCH_ROWS, segment_rows=SEGMENT_ROWS, max_rejected=MAX_REJECTED):
    """Import as much as the time allows. Returns (DONE | FAILED | MORE, state).

    run_id must be new for every run.
    """
    state = store.latest_step(source.import_id) or State(source.import_id)
    if state.status in (DONE, FAILED):
        return state.status, state
    job = _Run(store, source, run_id, remaining_ms, sleep, batch_rows, segment_rows, max_rejected, state)
    try:
        return job.go()
    except BadFile as err:
        if job.state.step:
            job.write_report()
        job.save(replace(job.state, step=job.state.step + 1, status=FAILED, message=str(err)))
        return FAILED, job.state


class _Run:
    def __init__(self, store, source, run_id, remaining_ms, sleep, batch_rows, segment_rows, max_rejected, state):
        self.store, self.source, self.run_id = store, source, run_id
        self.remaining_ms, self.sleep = remaining_ms, sleep
        self.batch_rows, self.segment_rows, self.max_rejected = batch_rows, segment_rows, max_rejected
        self.state = state
        self.table_works = state.imported > 0

    def go(self):
        state = self.state
        columns, body = self._read_header()
        if state.step == 0:
            start, line = body.end, body.next_line
        else:
            start, line = state.byte_offset, state.next_line
        records = read_records(self.source.read, self.source.size, start, line)

        finished = False
        while not finished:
            if self.state.rejected > self.max_rejected:
                raise BadFile(f'Stopped after more than {self.max_rejected} rejected rows. See the report.')
            before = self.state
            finished = self._segment(records, columns)
            # A run that made progress may hand over. Every run does at least one batch, or finishes.
            if self.state != before and self._short_of_time():
                return MORE, self.state
        self.write_report()
        self.save(replace(self.state, step=self.state.step + 1, status=DONE))
        return DONE, self.state

    def save(self, new):
        """Save a step. The insert may have worked even if it reports an error, so check whose it is."""
        for attempt in range(ATTEMPTS):
            if attempt:
                self.sleep(min(2 ** attempt, 10))
            try:
                self.store.insert_step(new, self.source.key, self.run_id)
                self.state = new
                return
            except (Duplicate, Unavailable):
                pass
            try:
                saved_by = self.store.step_run_id(new.import_id, new.step)
            except Unavailable:
                continue
            if saved_by == self.run_id:
                self.state = new
                return
            if saved_by is not None:
                raise Overtaken('Another run of this import is ahead. This one stops.')
        raise Unavailable('Could not save the progress of the import')

    def _short_of_time(self):
        return self.remaining_ms() < STOP_BEFORE_MS

    def _read_header(self):
        for record in read_records(self.source.read, self.source.size):
            try:
                names = [name.strip() for name in parse(record.data.removeprefix(b'\xef\xbb\xbf'))]
            except ValueError as err:
                raise BadFile(f'The header {err}.') from None
            if sorted(names) != sorted(COLUMNS):
                raise BadFile(f'The first line must have exactly these columns: {", ".join(COLUMNS)}')
            return names, record
        raise BadFile('The file is empty.')

    def _segment(self, records, columns):
        """Import some rows, then save the position. Returns True at the end of the file."""
        rows, rejects, last, count, at_end, broken = [], [], None, 0, True, None
        imported = 0
        while True:
            try:
                record = next(records, None)
            except BadFile as err:
                broken = err  # Keep what came before the broken record, then stop
                break
            if record is None:
                break
            last = record
            count += 1
            row, reason = self._to_row(record, columns)
            if row:
                rows.append((record.line, row))
            elif reason:
                rejects.append((record.line, '', reason))
            if len(rows) == self.batch_rows:
                imported += self._write(rows, rejects)
                rows = []
                if self._short_of_time():
                    at_end = False
                    break
            if count >= self.segment_rows:
                at_end = False
                break
        if rows:
            imported += self._write(rows, rejects)
        if last is None:
            if broken:
                raise broken
            return True

        # The part goes first, under this run's own name, so an overlapping run cannot replace it.
        # Only parts named in a saved step end up in the report.
        step = self.state.step + 1
        self.source.write_part(step, self.run_id, _to_csv(sorted(rejects)))
        self.save(replace(
            self.state, step=step, byte_offset=last.end, next_line=last.next_line,
            imported=self.state.imported + imported, rejected=self.state.rejected + len(rejects),
        ))
        if broken:
            raise broken
        return at_end

    def _to_row(self, record, columns):
        try:
            values = parse(record.data)
        except ValueError as err:
            return None, f'the row {err}'
        if not values:
            return None, None  # A blank line
        if len(values) != len(columns):
            return None, f'expected {len(columns)} values, found {len(values)}'
        row, reason = validate(dict(zip(columns, values)))
        if row:
            row['import_ref'] = f'{self.state.import_id}:{record.line}'
        return row, reason

    def _write(self, rows, rejects):
        """Insert a batch, whatever state an earlier attempt left it in. Returns rows imported."""
        batch, first_line = [], {}
        for line, row in rows:
            customer_id = row['customer_id']
            if customer_id in first_line:
                rejects.append((line, customer_id, f'customer_id is already on line {first_line[customer_id]}'))
            else:
                first_line[customer_id] = line
                batch.append((line, row))
        imported, refused = self._insert(batch, rejects)
        if imported:
            self.table_works = True
        if refused and len(batch) > 1:
            # Something in the batch is not acceptable. Go one by one to find out which row.
            again, refused = refused, []
            for line, row, _ in again:
                done, bad = self._insert([(line, row)], rejects)
                imported += done
                refused += bad
                if done:
                    self.table_works = True
        if refused and not self.table_works:
            # Not one row has ever gone in: a wrong column name is more likely than bad data.
            raise StoreError(f'Data Store refused every row. First reason: {refused[0][2]}')
        for line, row, reason in refused:
            rejects.append((line, row['customer_id'], f'Data Store refused the row: {reason}'))
        return imported

    def _insert(self, batch, rejects):
        """Returns (rows imported, [(line, row, reason)] refused by Data Store)."""
        imported = 0
        for attempt in range(ATTEMPTS):
            if attempt:
                self.sleep(min(2 ** attempt, 10))
            refusal = None
            try:
                self.store.insert_customers([row for _, row in batch])
                return imported + len(batch), []
            except (Duplicate, Unavailable):
                pass
            except Refused as err:
                refusal = str(err)
            # Some, all or none of the batch may be in the table now. Look instead of guessing.
            try:
                refs = self.store.find_import_refs([row['customer_id'] for _, row in batch])
            except Unavailable:
                continue
            left = []
            for line, row in batch:
                ref = refs.get(row['customer_id'])
                if ref is None:
                    left.append((line, row))
                elif ref == row['import_ref']:
                    imported += 1
                else:
                    rejects.append((line, row['customer_id'], self._taken(ref)))
            batch = left
            if not batch:
                return imported, []
            if refusal is not None:
                return imported, [(line, row, refusal) for line, row in batch]
        raise Unavailable('Data Store did not accept a batch after several attempts')

    def _taken(self, ref):
        import_id, _, line = (ref or '').partition(':')
        if import_id == self.state.import_id:
            return f'customer_id is already on line {line}'
        return 'customer_id is already in the table'

    def write_report(self):
        steps = self.store.saved_parts(self.state.import_id)
        if len(steps) != self.state.step:
            raise Unavailable('Some saved steps could not be read')
        parts = [self.source.read_part(step, run_id) for step, run_id in steps]
        self.source.write_report(_to_csv([('line', 'customer_id', 'reason')]) + b''.join(parts))


def _to_csv(rows):
    out = io.StringIO()
    csv.writer(out, lineterminator='\n').writerows([[_plain(value) for value in row] for row in rows])
    return out.getvalue().encode('utf-8')


def _plain(value):
    # Spreadsheets run cells that start with these characters as formulas.
    text = str(value)
    return "'" + text if text[:1] in ('=', '+', '-', '@', '\t', '\r') else text
