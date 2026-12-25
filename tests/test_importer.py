import csv
import io
import random
import re
import threading

import pytest
import requests

import main
from catalyst_store import Source, Store
from errors import Overtaken, SourceChanged, StoreError
from importer import State, run
from fakes import Died, FakeCatalyst, FakeContext, FakeJob

HEADER = 'customer_id,full_name,email,credit_limit\n'
KEY = 'uploads/customers.csv'


def row(n, name='Name'):
    return f'C{n},{name},c{n}@example.com,10.50\n'


def run_once(catalyst, fault=None, remaining=lambda: 900_000, run_id='run1', **kwargs):
    app = catalyst.app(fault)
    source = Source(app, 'bucket', KEY)
    options = {'batch_rows': 3, 'segment_rows': 5, **kwargs}
    outcome, state = run(Store(app), source, run_id, remaining, sleep=lambda s: None, **options)
    return outcome, state, source


def report(catalyst, source):
    return list(csv.DictReader(io.StringIO(catalyst.objects[source.report_key][0].decode())))


@pytest.fixture(params=[True, False], ids=['atomic batches', 'partial batches'])
def catalyst(request):
    return FakeCatalyst(atomic=request.param)


# 14 good rows and 4 bad ones, spread over several batches and segments.
MIXED = HEADER + ''.join(row(n) for n in range(1, 9)) + (
    'C9,Bad Mail,nope,1\n'
    + row(3, 'Repeated')
    + 'C10,"Two\nlines",c10@example.com,1\n'
    + 'short,row\n'
    + '\n'
) + ''.join(row(n) for n in range(11, 17))


def check_mixed(catalyst, state, source):
    ids = [c['customer_id'] for c in catalyst.tables['Customers']]
    assert sorted(ids) == sorted(f'C{n}' for n in [*range(1, 9), *range(11, 17)])
    assert (state.status, state.imported, state.rejected) == ('DONE', 14, 4)
    assert [(r['line'], r['customer_id']) for r in report(catalyst, source)] == [
        ('10', ''), ('11', 'C3'), ('12', ''), ('14', ''),
    ]


def test_import_and_report(catalyst):
    catalyst.upload(KEY, MIXED.encode())
    outcome, state, source = run_once(catalyst)
    assert outcome == 'DONE'
    check_mixed(catalyst, state, source)
    assert report(catalyst, source)[1]['reason'] == 'customer_id is already on line 4'
    assert catalyst.tables['Customers'][0]['credit_limit_cents'] == '1050'


def test_the_same_file_again_changes_nothing(catalyst):
    catalyst.upload(KEY, MIXED.encode())
    run_once(catalyst)
    before = [dict(c) for c in catalyst.tables['Customers']]
    outcome, state, source = run_once(catalyst, run_id='run2')
    assert outcome == 'DONE'
    assert catalyst.tables['Customers'] == before
    check_mixed(catalyst, state, source)


@pytest.mark.parametrize('kind', ['before', 'after'])
def test_killed_at_every_step_then_resumed(catalyst, kind):
    step = 0
    while True:
        fresh = FakeCatalyst(atomic=catalyst.atomic)
        fresh.upload(KEY, MIXED.encode())
        try:
            run_once(fresh, fault=lambda n, s=step: kind if n == s else None)
            break  # The run finished before this step
        except Died:
            pass
        _, state, source = run_once(fresh, run_id='run2')
        check_mixed(fresh, state, source)
        step += 1
    assert step > 20  # The loop really went through the calls


def test_every_answer_can_be_lost(catalyst):
    step = 0
    while True:
        fresh = FakeCatalyst(atomic=catalyst.atomic)
        fresh.upload(KEY, MIXED.encode())
        used = []

        def fault(n, s=step):
            used.append(n)
            return 'lost' if n == s else None
        try:
            _, state, source = run_once(fresh, fault=fault)
        except StoreError as err:
            assert 'secret' not in str(err)
            _, state, source = run_once(fresh, run_id='run2')
        check_mixed(fresh, state, source)
        if step > max(used):
            break
        step += 1
    assert step > 20  # The loop really went through the calls


def test_lost_insert_answers_are_settled_in_the_same_run(catalyst, monkeypatch):
    catalyst.upload(KEY, MIXED.encode())
    real, lost = catalyst.insert, []

    def insert(table, rows):
        out = real(table, rows)
        if lost.count(table) < 2:
            lost.append(table)
            raise requests.exceptions.ConnectionError('dropped')
        return out
    monkeypatch.setattr(catalyst, 'insert', insert)
    _, state, source = run_once(catalyst)
    assert sorted(lost) == ['CsvImportSteps'] * 2 + ['Customers'] * 2
    check_mixed(catalyst, state, source)


def test_short_of_time_every_run_moves_forward(catalyst):
    catalyst.upload(KEY, MIXED.encode())
    runs = 0
    outcome = 'MORE'
    while outcome == 'MORE':
        outcome, state, source = run_once(catalyst, remaining=lambda: 1000, run_id=f'run{runs}')
        runs += 1
        assert runs < 20
    assert runs > 3
    check_mixed(catalyst, state, source)


def overlap(catalyst, seed, count):
    """Run several imports in threads, one call at a time, in an order chosen by the seed."""
    rng, turn = random.Random(seed), threading.Condition()
    waiting, results = {}, [None] * count

    def wait_for_turn(me):
        with turn:
            waiting[me] = False
            turn.notify_all()
            turn.wait_for(lambda: waiting[me])
            del waiting[me]

    def work(me):
        def fault(n):
            wait_for_turn(me)
        try:
            # Different speeds, so the runs do not agree on where a step ends.
            results[me] = run_once(catalyst, fault=fault, run_id=f'run{me}', segment_rows=4 + me)[0]
        except StoreError as err:
            results[me] = type(err).__name__
        with turn:
            results[me] = results[me] or 'none'
            turn.notify_all()

    threads = [threading.Thread(target=work, args=(i,)) for i in range(count)]
    for thread in threads:
        thread.start()
    while True:
        with turn:
            # Everybody is either waiting for a turn or finished before the next call goes out.
            turn.wait_for(lambda: all(results[i] or waiting.get(i) is False for i in range(count)))
            ready = sorted(waiting)
            if not ready:
                break
            waiting[rng.choice(ready)] = True
            turn.notify_all()
    for thread in threads:
        thread.join()
    return results


def test_overlapping_runs_of_the_same_file(catalyst):
    seen = set()
    for seed in range(60):
        fresh = FakeCatalyst(atomic=catalyst.atomic)
        fresh.upload(KEY, MIXED.encode())
        seen.update(overlap(fresh, seed, 3))
        _, state, source = run_once(fresh, run_id='last')
        check_mixed(fresh, state, source)
    assert {'DONE', 'Overtaken'} <= seen


def test_a_step_is_saved_by_one_run_only(catalyst):
    catalyst.upload(KEY, MIXED.encode())
    seen = []

    def remaining():
        seen.append(None)
        if len(seen) == 1:
            run_once(catalyst, run_id='run2')
        return 900_000
    with pytest.raises(Overtaken):
        run_once(catalyst, remaining=remaining)
    _, state, source = run_once(catalyst, run_id='run3')
    check_mixed(catalyst, state, source)


def test_the_report_has_every_part_of_a_long_import(catalyst):
    store = Store(catalyst.app())
    for step in range(1, 702):
        store.insert_step(State('i1', step=step), KEY, 'r')
    assert [step for step, _ in store.saved_parts('i1')] == list(range(1, 702))


def test_rows_that_were_there_before_are_reported_not_overwritten(catalyst):
    catalyst.tables['Customers'].append({'ROWID': '1', 'customer_id': 'C2', 'full_name': 'Old', 'import_ref': None})
    catalyst.upload(KEY, (HEADER + row(1) + row(2) + row(3)).encode())
    _, state, source = run_once(catalyst)
    assert (state.imported, state.rejected) == (2, 1)
    assert report(catalyst, source)[0]['reason'] == 'customer_id is already in the table'
    assert catalyst.tables['Customers'][0]['full_name'] == 'Old'


def test_ids_that_differ_only_in_case_are_two_customers(catalyst):
    catalyst.upload(KEY, (HEADER + row(1) + row(2)).encode())
    run_once(catalyst)
    # C2 is taken, so the batch fails and the rows are read back. The query finds c1 as C1, too.
    catalyst.upload(KEY, (HEADER + 'c1,Name,x@example.com,1\n' + row(2) + row(3)).encode())
    _, state, source = run_once(catalyst, run_id='run2')
    assert (state.imported, state.rejected) == (2, 1)
    assert [r['customer_id'] for r in report(catalyst, source)] == ['C2']


def test_a_row_data_store_refuses_does_not_stop_the_others(catalyst):
    catalyst.refuse = lambda r: r.get('full_name') == 'Odd'
    catalyst.upload(KEY, (HEADER + row(1) + row(2, 'Odd') + row(3) + row(4)).encode())
    _, state, source = run_once(catalyst)
    assert (state.status, state.imported, state.rejected) == ('DONE', 3, 1)
    assert 'Invalid value' in report(catalyst, source)[0]['reason']


def test_if_every_row_is_refused_the_setup_is_wrong_not_the_data(catalyst):
    catalyst.refuse = lambda r: 'customer_id' in r
    catalyst.upload(KEY, MIXED.encode())
    with pytest.raises(StoreError, match='refused every row'):
        run_once(catalyst)
    assert catalyst.tables['CsvImportSteps'] == []
    catalyst.refuse = lambda r: False
    _, state, source = run_once(catalyst, run_id='run2')
    check_mixed(catalyst, state, source)


@pytest.mark.parametrize('text, message', [
    ('', 'empty'),
    ('id,name\n1,x\n', 'exactly these columns'),
    (HEADER.encode('utf-16').decode('latin-1'), 'columns|valid'),
])
def test_files_that_cannot_be_imported(catalyst, text, message):
    catalyst.upload(KEY, text.encode('latin-1'))
    outcome, state, _ = run_once(catalyst)
    assert outcome == 'FAILED'
    assert catalyst.tables['Customers'] == []
    saved = catalyst.tables['CsvImportSteps'][-1]
    assert saved['import_status'] == 'FAILED'
    assert re.search(message, saved['message'])
    assert run_once(catalyst, run_id='run2')[0] == 'FAILED'


def test_a_broken_quote_keeps_the_rows_before_it(catalyst):
    catalyst.upload(KEY, (HEADER + row(1) + 'bad\n' + row(2) + 'C3,"open,c3@example.com,1\n' + row(4)).encode())
    outcome, state, source = run_once(catalyst)
    assert outcome == 'FAILED'
    assert 'line 5' in state.message
    assert [c['customer_id'] for c in catalyst.tables['Customers']] == ['C1', 'C2']
    assert (state.imported, state.rejected) == (2, 1)
    assert len(report(catalyst, source)) == 1


def test_too_many_rejected_rows_stops_the_import(catalyst):
    catalyst.upload(KEY, (HEADER + 'bad\n' * 50).encode())
    outcome, state, source = run_once(catalyst, max_rejected=7)
    assert outcome == 'FAILED'
    assert state.rejected == 10
    assert len(report(catalyst, source)) == 10


def test_byte_order_mark_and_other_column_order(catalyst):
    text = '\ufeffemail,credit_limit,customer_id,full_name\r\na@example.com,5,C1,"Lee, Morgan"\r\n'
    catalyst.upload(KEY, text.encode())
    _, state, _ = run_once(catalyst)
    assert state.imported == 1
    assert catalyst.tables['Customers'][0]['full_name'] == 'Lee, Morgan'


def test_replacing_the_file_during_an_import_stops_it(catalyst):
    catalyst.upload(KEY, MIXED.encode())

    def fault(n):
        if n == 4:
            catalyst.upload(KEY, (HEADER + row(99)).encode())
    with pytest.raises(SourceChanged):
        run_once(catalyst, fault=fault)


def test_report_cells_cannot_become_formulas(catalyst):
    catalyst.refuse = lambda r: r.get('customer_id') == '-1'
    catalyst.upload(KEY, (HEADER + row(1) + '-1,Name,x@example.com,1\n').encode())
    _, _, source = run_once(catalyst)
    assert report(catalyst, source)[0]['customer_id'] == "'-1"


# The handler


@pytest.fixture
def deployed(catalyst, monkeypatch):
    monkeypatch.setenv('IMPORT_BUCKET', 'bucket')
    seen = {}

    def initialize(**kwargs):
        seen.update(kwargs)
        return catalyst.app(seen.get('fault'))
    monkeypatch.setattr(main.zcatalyst_sdk, 'initialize', initialize)
    catalyst.seen = seen
    return catalyst


def test_handler_success(deployed):
    deployed.upload(KEY, MIXED.encode())
    context = FakeContext()
    main.handler(FakeJob(KEY), context)
    assert context.closed == ['success']
    assert deployed.seen['scope'] == 'admin' and deployed.seen['req'] is context
    assert deployed.jobs == []


def test_handler_submits_the_next_job(deployed):
    deployed.upload(KEY, (HEADER + ''.join(row(n) for n in range(250))).encode())
    context = FakeContext(remaining=lambda: 1000)
    main.handler(FakeJob(KEY, retries=2), context)
    assert context.closed == ['success']
    assert deployed.jobs == [{
        'job_name': 'import_customers', 'jobpool_id': '11', 'target_type': 'Function', 'target_id': '22',
        'params': {'object_key': KEY}, 'job_config': {'number_of_retries': 2, 'retry_interval': 900},
    }]
    main.handler(FakeJob(KEY), FakeContext())
    assert len(deployed.tables['Customers']) == 250


@pytest.mark.parametrize('text, remaining', [
    (MIXED, 900_000), (MIXED * 40, 1000), ('id,name\n1,x\n', 900_000),
    (HEADER + row(1) + 'C2,"open,c2@example.com,1\n', 900_000),
], ids=['done', 'more to do', 'wrong header', 'broken quote'])
def test_the_log_names_a_report_only_if_there_is_one(deployed, caplog, text, remaining):
    caplog.set_level('INFO')
    deployed.upload(KEY, text.encode())
    main.handler(FakeJob(KEY), FakeContext(remaining=lambda: remaining))
    assert ('/errors.csv' in caplog.text) == any(key.endswith('/errors.csv') for key in deployed.objects)


@pytest.mark.parametrize('object_key', [None, '', 'missing.csv', 'import-reports/x.csv'])
def test_handler_bad_parameter(deployed, object_key):
    context = FakeContext()
    main.handler(FakeJob(object_key), context)
    assert context.closed == ['failure']


def test_logs_have_no_signed_url(deployed, caplog):
    deployed.upload(KEY, MIXED.encode())
    for step in range(12):
        deployed.seen['fault'] = lambda n, s=step: 'lost' if n == s else None
        main.handler(FakeJob(KEY), FakeContext())
    assert 'network error (ReadTimeout)' in caplog.text
    assert 'secret' not in caplog.text
