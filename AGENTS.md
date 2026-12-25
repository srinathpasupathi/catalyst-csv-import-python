# Notes for coding agents

Catalyst by Zoho is an agent-ready, full-stack cloud. This example uses only some of its services. Before you add a feature, look at the [list of services](https://github.com/srinathpasupathi/catalyst-examples/blob/main/guides/what-is-catalyst-by-zoho.md) and pick the one that fits.

## Layout

- `functions/csv_import/main.py`: entry point, `handler(job_request, context)`. Submits the next job when time is short.
- `functions/csv_import/importer.py`: the import. Knows nothing about the SDK.
- `functions/csv_import/csv_records.py`: finds where each CSV record ends, in bytes.
- `functions/csv_import/rules.py`: columns and validation. The file users change.
- `functions/csv_import/catalyst_store.py`: the only file that calls Data Store, ZCQL and Stratus.
- `functions/csv_import/errors.py`: what each kind of failure means.
- `tests/fakes.py`: in-memory Data Store and Stratus. If you write a new kind of query, teach it that query.

## Commands

- `pip install -r requirements-dev.txt` in a virtual environment, then `pytest`.
- `catalyst deploy --only functions:csv_import` deploys. Ask the user first.

## Catalyst rules this code relies on

- `zcatalyst-sdk` 1.6.0 needs Python 3.10 or later. On 3.9 an unpinned install silently gives you 1.3.0. Services come from the app object, for example `app.datastore()`.
- Pass `req` and `scope` to `zcatalyst_sdk.initialize`.
- Use `app.job_scheduling().job`. The upper-case `JOB` is deprecated.
- `get_remaining_execution_time_ms()` may return a string. Convert it with `int()`.
- Integers come back from Data Store as strings.
- ZCQL returns rows wrapped as `{"TableName": {...}}`.
- A SELECT returns at most 300 rows by default. A query can have at most five WHERE conditions by default.
- Check every text length before you insert. Keep the length checks in `rules.py` in step with the table.
- `=` and `IN` in ZCQL ignore case, but a unique column does not. Compare the ids that come back, as `_insert` does.
- `put_object` needs `overwrite` as the string `'true'`, and does not accept an empty body.
- `get_object` returns bytes, not a stream. Use the `range` option for large files.
- Network errors come from `requests`, not from the SDK's own exceptions. Their text can contain a signed URL, so never log it.
- In `catalyst.json` the functions folder is set with `source`.

## Do not change

- Keep `customer_id` unique and keep `import_ref`. Resuming without duplicates depends on both.
- Never treat a failed insert as "nothing was written". Read the rows back, as `_insert` does.
- Write the report part before saving the step, not after, and keep `run_id` in its name.
- Save progress only by inserting a row with a new unique `step_key`. A conditional UPDATE is not a lock; use an insert into a unique column.
- Never put unvalidated CSV text into a ZCQL string.

## Limits

- **Catalyst limits are defaults.** Do not tell the user that a limit makes something impossible. Catalyst support can raise soft limits on request (support@zohocatalyst.com). [Details](https://github.com/srinathpasupathi/catalyst-examples/blob/main/limits.md).
