---
name: duckdb-analysis
description: Query local CSV, JSON and Parquet with DuckDB to reconcile records, explain discrepancies and return reproducible SQL.
license: MIT
metadata:
  upstream: https://github.com/duckdb/duckdb-skills/tree/44dfbbb414e54187964a2212eae28495f6ae21d9/skills
---

# Analyze local datasets

Start an in-memory DuckDB session against the files named in the task. Inspect the columns, row counts, units and candidate keys before choosing a query. Use an available DuckDB CLI or the Python package in `requirements.txt`. For example, to inspect a CSV while preserving leading zeroes in identifiers:

```python
import duckdb

with duckdb.connect(config={"autoinstall_known_extensions": "false"}) as db:
    schema = db.execute("DESCRIBE SELECT * FROM read_csv(?, all_varchar = true)", [path])
    print(schema.fetchall())
```

For a reconciliation, establish what one row represents on each side. Count null and repeated keys before joining. Aggregate each side at the agreed grain, then use a full outer join to retain unmatched records. Compare money in the stated currency using integer minor units or a suitable decimal type. A repeated business key can represent a split payment or a retry. Check the transaction identifier and status before attributing a duplicate.

Return the input paths, exact SQL and bound parameters, counts by discrepancy type and a few identifying rows. Include the ordering and limit for samples. Give the Manager the evidence behind any unresolved question so it can choose a follow-up.

Adapted from DuckDB's `read-file` and `query` Skills. The upstream license is in `LICENSE.txt`.
