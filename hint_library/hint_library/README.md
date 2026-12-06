# Oracle SQL Hint Library

Suggests optimizer hints for a given query pattern and generates the modified SQL.
Pure Python (standard library); `oracledb` is only needed for the optional `--db` plan capture.

## Implementation steps (map to the task)
| Step | Function | What it does |
|---|---|---|
| 1. Parse input SQL to detect joins and filters | `parse_sql()` | Extracts tables/aliases, explicit JOIN..ON and implicit (comma) joins, filters (`=`, `IN`, `BETWEEN`, `LIKE '%x'`, functions on columns), GROUP BY / ORDER BY / aggregates / row limits / subqueries |
| 2. Map patterns to hint templates | `suggest_hints()` + `hint_rules.json` | Each detected pattern selects a rule; templates use `{alias}`, `{driver}`, `{inner}`, `{order}` placeholders. `table_stats.json` marks tables SMALL/LARGE to choose nested loops vs hash join |
| 3. Generate modified SQL with hints attached | `apply_hints()` | Inserts `/*+ ... */` after SELECT (merges with an existing hint, no duplicates). Non-SELECT statements are untouched |
| 4. Test against sample queries and log plan changes | `run_tests()`, `test_hint_library.py`, `sample_queries.sql` | Runs 10 sample queries, writes `plan_changes.log`. With `--db`, runs `EXPLAIN PLAN` on original and hinted SQL and logs the diff |

## Pattern -> hint rules
| Rule | Detected pattern | Hint |
|---|---|---|
| INDEX_SELECTIVE_FILTER | single table, `=` / IN / BETWEEN filter | `INDEX(alias)` |
| FULL_LEADING_WILDCARD | `LIKE '%x'` | `FULL(alias)` |
| FULL_FUNCTION_ON_COLUMN | `UPPER(col) = ...` etc. | `FULL(alias)` |
| PARALLEL_FULL_SCAN_AGG | unfiltered aggregate on large table | `FULL(a) PARALLEL(a 4)` |
| NL_SMALL_DRIVES_LARGE | small table joined to large table | `LEADING(small) USE_NL(large)` |
| NL_FILTERED_DRIVES | two large tables, one filtered | `LEADING(filtered) USE_NL(other)` |
| HASH_JOIN_LARGE | two large tables, no filter | `LEADING(a) USE_HASH(b)` |
| LEADING_MULTI_JOIN | 3+ tables | `LEADING(a b c ...) USE_HASH(last)` |
| FIRST_ROWS_LIMIT | `ROWNUM` / `FETCH FIRST n` | `FIRST_ROWS(10)` |
| CARTESIAN_WARNING | no join predicate | warning only |

Edit `hint_rules.json` / `table_stats.json` to add rules or change table sizes.

## Usage
```
python hint_library.py "SELECT * FROM employees e WHERE e.employee_id = 100"
python hint_library.py -f sample_queries.sql --log            # offline, writes plan_changes.log
python hint_library.py -f sample_queries.sql --db hr/pwd@localhost:1521/ORCLPDB1   # real plan diff
python test_hint_library.py                                   # unit tests (9 pass)
```

## Notes
- Parsing is regex-based (good for the common SELECT patterns above, not a full SQL parser).
- Hints are suggestions: always verify with the plan (`--db`) before using them in production.
