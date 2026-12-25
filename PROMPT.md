# The prompt

Open this folder in Claude Code, Codex or Cursor, fill in the last line, and paste this:

```text
Set up this CSV import in my own Catalyst project. Read README.md and AGENTS.md first.

1. Check that Python 3.13 and the Catalyst CLI are installed and I'm logged in. If not, tell me what to run and wait.
2. Show me my Catalyst projects and ask which one to use. Don't pick one for me.
3. Run `catalyst init` for that project. Keep the existing catalyst.json and functions folder.
4. If my columns are different from the example, change rules.py, the table and the tests to match them.
   Keep one unique column and keep import_ref.
5. Create the two tables from the README. The unique columns must be unique from the start.
   If you can't create tables, give me the steps for the console and wait.
6. Ask me which bucket to use, and put its name in functions/csv_import/catalyst-config.json.
7. Run the tests in a virtual environment. Stop if one fails.
8. Show me what will be deployed and ask me. Then run `catalyst deploy --only functions:csv_import`.
9. Walk me through the job pool, then import examples/customers.csv and show me the last CsvImportSteps row and the report.
   Submit the same job again and check that no rows were added.

My CSV columns are: <write them here, and say which one is unique>
```
