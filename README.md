# Large CSV import in Python on Catalyst by Zoho

A Python job function that imports a large CSV file from Stratus into Data Store on [Catalyst by Zoho](https://catalyst.zoho.com/), and picks up where it stopped if it runs out of time.

I work on Catalyst at Zoho. This is my own example, not an official Zoho product.

**About Catalyst by Zoho:** it is an [agent-ready, full-stack cloud](https://catalyst.zoho.com/). One project brings front-end hosting, functions, app hosting, databases, file storage, sign-in, jobs, events and AI services. Coding agents can work with it through [agent skills](https://catalyst.zoho.com/catalyst-agent-skills.html), an [MCP server](https://docs.catalyst.zoho.com/en/ai-toolkit/catalyst-mcp-server/overview/) and a [CLI mode without prompts](https://docs.catalyst.zoho.com/en/ai-toolkit/ni-cli/motivation/).

What it does:

- checks every row, and imports the good ones even if others are bad;
- writes rows in batches of 100;
- saves its position, so a stopped import continues without duplicates;
- writes a CSV report with the line number and reason for every rejected row.

## How it works

```text
CSV in Stratus --> job function csv_import --> Customers table
                        |        |
                        |        `--> CsvImportSteps table (position and counts)
                        `--> import-reports/<import id>/errors.csv in Stratus
```

1. You submit a job with the name of the file.
2. The function downloads the file in 1 MB pieces, so the whole file is never in memory.
3. After at most 2,000 rows it writes that part of the report, then saves the byte position as a new row in `CsvImportSteps`.
4. With less than two minutes left, it submits the same job again and ends. The next run starts at the saved position.

A job function has a [limit of 15 minutes](https://docs.catalyst.zoho.com/en/serverless/help/functions/job-functions/) by default. An Advanced I/O function has [30 seconds](https://docs.catalyst.zoho.com/en/serverless/help/functions/advanced-io/) by default, which is why this is a job.

### Why there are no duplicates

Data Store has no transactions, so a run can stop after writing rows and before saving its position. The next run then sends some rows again. Two runs of the same file can also overlap. Three things make that safe:

- `customer_id` is a unique column, so Data Store refuses the second copy.
- Each row stores `import_ref`, which is the import id and the line number. When an insert fails or gets no answer, the function reads those rows back. If `import_ref` matches, the row was already imported. If it doesn't, the `customer_id` was taken by something else, and the row goes into the report.

- Each saved position is a row with a unique key, `<import id>:<step>`. If two runs reach the same step, only one insert succeeds. The other run stops, and its part of the report is not used.

The position is not kept in one row that every run updates. A conditional UPDATE is not a lock; use an insert into a unique column.

The import id comes from the bucket, the file name and the file's content tag. Submitting the same file twice does nothing the second time.

## Set it up

You need a Catalyst project, Python 3.13 on your machine for the deploy step, and the Catalyst CLI (`npm install -g zcatalyst-cli`, then `catalyst login`). The SDK version used here needs Python 3.10 or later.

### 1. Create the tables

In the console, open **Data Store** and create these tables. Set **Is Unique** when you create the column, because [it cannot be changed later](https://docs.catalyst.zoho.com/en/cloud-scale/help/data-store/columns/).

**Customers**

| Column | Type | Unique |
|---|---|---|
| `customer_id` | Var Char (50) | Yes |
| `full_name` | Var Char (255) | |
| `email` | Var Char (255) | |
| `credit_limit_cents` | BigInt | |
| `import_ref` | Var Char (60) | |

**CsvImportSteps**

| Column | Type | Unique |
|---|---|---|
| `step_key` | Var Char (60) | Yes |
| `import_id` | Var Char (32) | |
| `step_no` | BigInt | |
| `object_key` | Var Char (255) | |
| `import_status` | Var Char (20) | |
| `byte_offset` | BigInt | |
| `next_line` | BigInt | |
| `imported_rows` | BigInt | |
| `rejected_rows` | BigInt | |
| `message` | Var Char (255) | |
| `run_id` | Var Char (32) | |

New tables let the `App User` role read them. Only the function needs these tables, so open [Scopes & Permissions](https://docs.catalyst.zoho.com/en/cloud-scale/help/data-store/scopes-and-permissions/) for both and clear every permission of `App User`.

### 2. Create a bucket

Create a bucket in **Stratus**. Put its name in `IMPORT_BUCKET` in `functions/csv_import/catalyst-config.json`. The reports go into the same bucket, so keep it private.

### 3. Deploy

The project ID is in the [General settings](https://docs.catalyst.zoho.com/en/getting-started/set-up-a-catalyst-project/general-settings/) of your project, and the org ID is part of the [console URL](https://docs.catalyst.zoho.com/en/getting-started/catalyst-organizations/).

```bash
catalyst init --org YOUR_ORG_ID -p YOUR_PROJECT_ID -ni
catalyst deploy --only functions:csv_import
```

Check afterwards that the content of `catalyst.json` is unchanged. The CLI installs `requirements.txt` during the deploy.

### 4. Create a job pool

Under **Job Scheduling**, [create a job pool](https://docs.catalyst.zoho.com/en/job-scheduling/help/implementation/create-jobpool/) of type **Function**. Give it more memory than the function has.

## Run an import

**Upload the file.** Use the SDK or the REST API. The docs say that [downloading a file in parts](https://docs.catalyst.zoho.com/en/sdk/python/v1/cloud-scale/stratus/download-object/) needs a file that was uploaded that way. This example is for the US data center and the Development environment. The [API page](https://docs.catalyst.zoho.com/en/api/code-reference/cloud-scale/stratus/upload-object/) lists the other domains. The token needs the scope `Stratus.fileop.CREATE`.

```bash
curl -X PUT "https://YOUR_BUCKET-development.zohostratus.com/uploads/customers.csv" \
  -H "Authorization: Zoho-oauthtoken YOUR_TOKEN" \
  -H "compress: false" -H "Content-Type: text/csv" \
  --data-binary @examples/customers.csv
```

**Submit the job.** In the console, [submit a job](https://docs.catalyst.zoho.com/en/job-scheduling/help/implementation/submit-instant-job/) to the pool with `csv_import` as the target and one parameter, `object_key` = `uploads/customers.csv`. Open the advanced options and set 3 retries, so a run that is cut off continues by itself.

Or use the [REST API](https://docs.catalyst.zoho.com/en/api/code-reference/job-scheduling/job/submit-job/submit-function-job/), with a token that has the scope `ZohoCatalyst.job.CREATE`. Change the domain here too if your data center is not the US one:

```bash
curl -X POST "https://api.catalyst.zoho.com/baas/v1/project/YOUR_PROJECT_ID/job_scheduling/job" \
  -H "Authorization: Zoho-oauthtoken YOUR_TOKEN" -H "Content-Type: application/json" \
  -H "Environment: Development" \
  -d '{"source_type":"API","job_name":"import_customers","jobpool_id":"YOUR_POOL_ID",
       "target_type":"Function","target_id":"YOUR_FUNCTION_ID",
       "params":{"object_key":"uploads/customers.csv"},
       "job_config":{"number_of_retries":3,"retry_interval":900}}'
```

**Look at the result.** The row with the highest `step_no` in `CsvImportSteps` shows the status and the counts:

| `import_status` | Meaning |
|---|---|
| `RUNNING` | Not finished. Submit the job again if nothing is running |
| `DONE` | Finished. Some rows may be in the report |
| `FAILED` | The file itself is the problem. `message` says why. Rows before the problem stay imported |

The sample file gives 2 imported rows, 3 rejected rows and this report at `import-reports/<import id>/errors.csv`. The function's log shows the full path.

```csv
line,customer_id,reason
4,,email is not a valid address
5,C-1001,customer_id is already on line 2
6,,credit_limit must be a number like 2500 or 2500.00
```

## Use your own columns

1. Change `COLUMNS` and `validate` in `functions/csv_import/rules.py`.
2. Change the `Customers` table to match. Keep `import_ref`, and keep one unique column.
3. If the unique column is not `customer_id`, rename it in `importer.py` and `catalyst_store.py` too. Its pattern must not allow quotes, because the value goes into a query.

## Things that can catch you out

- **Use Python 3.10 or later on your own machine.** On Python 3.9, `pip install zcatalyst-sdk` without a version installed 1.3.0 instead of 1.6.0, with no error. The version is pinned here for that reason.
- **Leave time between retries.** The REST example uses 900 for `retry_interval`. The docs show this value in seconds on one page and in milliseconds on others, so check the interval in the console after the first job.
- **This adds rows. It does not update them.** A `customer_id` that is already in the table goes into the report, and the old row stays as it is.
- **Use a new name for every file.** If you replace a file during an import, the run stops. The next run treats the new content as a new import.
- **One duplicate refuses the whole batch.** Measured on 25 December 2026 in the Development environment: `insert_rows` kept none of the rows if one of them had a `customer_id` that was taken. The docs don't promise that, so the function reads the table back instead of guessing.
- **Check every text length before you insert.** `rules.py` does it. Change the check and the column together.
- **`C-1` and `c-1` are two customers.** The unique column accepts both.
- **If Data Store refuses every row, the job fails and nothing is reported as bad data.** A wrong column name is the usual reason. Fix the table and submit the same job again.
- **Files must be UTF-8 with commas.** Values with line breaks work if they are quoted. A missing closing quote stops the import, with the line number.
- **The import stops after more than 10,000 rejected rows.** The report is put together in memory, and a file that bad usually has a different problem. Change `MAX_REJECTED` if you need to.
- **Two jobs for the same file waste work.** No row is imported twice, but both runs do the same work until one of them saves a step. The other then ends as failed. That is harmless.
- **The numbers here are choices, not platform limits.** The batch size, the 2,000 rows and the 1 MB pieces are at the top of `importer.py` and `csv_records.py`.
- **Network errors are logged by type only.** Their text can contain a signed download address.

## When not to use this

- Every row is already clean and you don't need a report per row. Data Store has a [bulk write](https://docs.catalyst.zoho.com/en/cloud-scale/help/data-store/bulk-operations/) that loads a CSV from Stratus without any code of yours, and its API can also [update rows](https://docs.catalyst.zoho.com/en/api/code-reference/cloud-scale/data-store/bulk-write-rows/create-bulk-write-job/).
- You have a few rows from a web form. Insert them directly.

## Status

Run live on 25 December 2026 in the Development environment, with made-up customers:

- files with 6,000 and 30,000 records, including bad rows. Every stored row and every line of the report was as expected;
- the same file again: no new rows;
- an import that continued over five jobs, each submitted by the one before (with a shorter time budget, set for this test);
- three runs of the same file at once: one finished, two stopped, no duplicates;
- a wrong header, an open quote, a missing file, and a `customer_id` that was taken.

[RESULTS.md](RESULTS.md) has the numbers. **Not tested live:** the `curl` commands with a real token (the same calls worked through the SDK), the console steps, a job that is cut off at the time limit, retries after a failure, and a connection that breaks during a write.

Also tested locally with 76 automated tests on Python 3.11 and 3.13, with `zcatalyst-sdk` 1.6.0.

The tests run the real queries against an in-memory stand-in for Data Store and Stratus. They cover:

- a run that is killed before or after every single call, then resumed;
- every answer lost once;
- three overlapping runs of the same file, with their calls mixed in 60 different orders;
- batches that keep some rows after a failure, and batches that keep none;
- ids that differ only in capital letters;
- the installed SDK against a local server. It sent an insert once, and a read again, when the connection dropped.

To run them:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest
```

## Limits

Limits of Catalyst itself that this repo mentions are defaults or what one test project showed, not fixed ceilings. Catalyst support can raise soft limits on request: write to support@zohocatalyst.com with your project, the limit and the number you need. See [Catalyst limits and how to raise them](https://github.com/srinathpasupathi/catalyst-examples/blob/main/limits.md).

## Related examples

- [catalyst-currency-rates](https://github.com/srinathpasupathi/catalyst-currency-rates): convert currencies with daily European Central Bank rates
- [catalyst-cron-heartbeat](https://github.com/srinathpasupathi/catalyst-cron-heartbeat): get an alert when a scheduled job did not run
- [catalyst-feed-digest](https://github.com/srinathpasupathi/catalyst-feed-digest): read RSS and Atom feeds and make one digest a day
- [catalyst-file-share](https://github.com/srinathpasupathi/catalyst-file-share): share files by a link with an expiry and a download limit

All examples, sorted by what you want to build: [catalyst-examples](https://github.com/srinathpasupathi/catalyst-examples).

## License

MIT
