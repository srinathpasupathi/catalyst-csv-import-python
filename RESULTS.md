# Test results

What happened when this import ran on a live Catalyst project. All customers were made up.

I work on Catalyst at Zoho. This is my own example, not an official Zoho product.

## Setup

| | |
|---|---|
| Test date | 25 December 2026 |
| Catalyst environment | Development, shared with other tests |
| Data centre | India (`.in`) |
| Function | Job function, stack `python_3_13`, 256 MB |
| Tables and bucket | Created as in the README. The bucket was private: reading a file without a login gave 403 |

These are observations from one morning, not guarantees.

The test files came from a script that also wrote down which rows should go in and which should be rejected. After each import, every stored `customer_id` with its line number, and every line of the report, was compared with that list. The bad rows had a wrong address, a repeated `customer_id` close by or far away, a line break in a name, or missing values. The good rows included quotes, commas, accents and an emoji.

A temporary function uploaded the files and submitted the jobs through the Python SDK. It is not part of this repo.

## Imports

| File | Imported | Rejected | Rows and report as expected |
|---|---|---|---|
| `examples/customers.csv` | 2 | 3 | Yes, the report is the one in the README |
| 283 KB, 6,000 records | 5,945 | 48 | Yes |
| The same file again | 0 more | | Yes, the job ended within a second |
| 1.47 MB, 30,000 records, read in two pieces | 29,728 | 238 | Yes |

The largest import took about 66 seconds. The other rows of each file were blank lines.

## Continuing in a new job

For this test only, a copy of the function handed over after about 3 seconds instead of 13 minutes. The job was submitted once, for a file of 6,000 records. The log shows five jobs, each submitted by the one before:

```text
MORE, imported 1196, rejected 12
MORE, imported 2691, rejected 22
MORE, imported 4186, rejected 35
MORE, imported 5681, rejected 48
DONE, imported 5945, rejected 48
```

`Customers` had 5,945 rows from this file, no `customer_id` twice, and one report covered all five jobs.

## Three runs of the same file at once

Three jobs for one new file started within a second:

```text
import stopped: Overtaken: Another run of this import is ahead. This one stops.
import stopped: Overtaken: Another run of this import is ahead. This one stops.
DONE, imported 5945, rejected 48
```

Again 5,945 rows, no `customer_id` twice, and the report was correct.

## What `insert_rows` does with one bad row

| Batch | Rows kept |
|---|---|
| One `customer_id` is taken: first, in the middle or last | None, `DUPLICATE_VALUE` |
| The same, with 100 rows | None, `DUPLICATE_VALUE` |
| The same `customer_id` twice in the batch | None, `DUPLICATE_VALUE` |
| Text in a BigInt column | None, `INVALID_INPUT` |
| 300 characters in a Var Char (255) column | All, and the text was cut to 255 characters without an error |

## Files and jobs with a problem

| Case | Result |
|---|---|
| Wrong column names | `FAILED`, with the names it needs. Nothing imported |
| A quote that is never closed on line 3 | `FAILED`, with the line number. The row before it stayed |
| `customer_id` already in the table | In the report. The other rows were imported |
| File does not exist | The job failed, and nothing was written |

## Bug found by these tests

The log named a report file even when there was none, for example after a wrong header. It now says `none` or `none yet`.

## Not tested live

- The `curl` commands with a real OAuth token. With a placeholder token, both addresses answered 401. The same upload and the same job submission worked through the Python SDK.
- The console steps, and a file uploaded in the console.
- A job that Catalyst stops at the time limit, retries after a failure, and the unit of `retry_interval`.
- A connection that breaks during a write.
- Replacing the file during an import, and more than 10,000 rejected rows.
