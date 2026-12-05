# fxapK 1.1.0 - FiveM SQL resource scanner and maker.

**fxapK** is a static FiveM resource scanner. Point it at a `resources` folder;
it reads manifests, Lua/JS/TS, `.sql` files and docs, pulls SQL out of string
literals, and finds every table the pack uses but never creates. Then it
synthesizes the missing `CREATE TABLE` statements from what the code actually
does.

## What it catches

- **Missing tables** - a resource runs `SELECT`/`INSERT`/`UPDATE`/`JOIN`
  against a table that no `.sql`, code literal or doc fenced block creates.
- **Column gaps** - a table is created somewhere, but a resource touches a
  column the schema never defines. Matching is case-insensitive.
- **Done SQL** - a resource with DB calls but no `.sql` file.
- **Framework-scoped tables** - references that only run on a framework other
  than the one the server is running. These get a complete schema too, but are
  not reported as active breaks.
- **Dynamic SQL** - table names assembled at runtime are listed for manual
  review, never scaffolded.

Framework core tables (ESX, QBCore, QBox, Ox, vRP) are recognised and skipped
so a fresh server pack does not get a fake `users` or `players` table drafted.
A core table that belongs only to a framework the server does not run is moved
to the framework-scoped section instead of being called a missing table.

## How the SQL is synthesized

For every table without a `CREATE`, fxapK collects:

- column lists and value types from `INSERT ... VALUES` rows
- `UPDATE ... SET` pairs and `ON DUPLICATE KEY UPDATE` assignments
- `SELECT` lists, `WHERE` / `JOIN ON` filters, `GROUP BY`, `ORDER BY`,
  `HAVING` clauses, with table aliases resolved
- row fields read after the query - `for _, row in pairs(result) do
  row.name`, `result[1].plate`, plus helper functions like
  `FormatPlayersQuery(data)` that turn raw rows into tables
- parameter kinds from the argument table after the query literal
  (`json.encode`, `GetHashKey`, `os.time`, numbers, booleans, strings)
- JSON markers from `json.decode(...)` / `json.encode(...)`
- framework scope from enclosing `if`/`else` branches, early-return guards
  and framework folders in the resource path

Then the builder picks:

- primary key: `id` -> `plate` -> `name` -> `citizenid`, otherwise an
  auto-increment `id` is added
- indexes: equality/filter columns, capped at 6
- types: collected evidence first, column-name vocabulary second
- JSON columns: `LONGTEXT` with a `/* JSON */` marker
- engine: `ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci`

Scope labels use `+` joins: `QBCore`, `not-ESX`, `ESX+not-QBox`. An empty
scope means unconditional. Active gaps and framework-scoped tables are
separated in the SQL, Markdown, JSON and terminal output.

## Run the GUI

```bat
python fxapk.py
```

```
fxapk> scan "E:\server\server-data\resources"
fxapk> report
fxapk> report player_vehicles
fxapk> tables players
fxapk> resource [lsr]/s4-vehicleshop
fxapk> dynamic
fxapk> export
fxapk> open
```

Commands: `scan`, `stop`, `status`, `report`, `tables`, `resources`,
`resource`, `dynamic`, `export`, `open`, `history`, `clear`, `about`, `quit`.

Keys: `enter` run, `up/down` history, `tab` complete, `esc` stop a scan,
`ctrl+l` clear, `F1` help.

`scan --all` also walks `[disabled]`, `[unused]`, `[old]`, `[archive]` and
`[backup]` folders. By default those are skipped. `scan` with no path rescans
the last folder.

## Headless

```bat
python fxapk.py --scan "E:\server\server-data\resources"
python fxapk.py --scan "E:\server\server-data\resources" --out "D:\sql-drafts"
python fxapk.py --scan "E:\server\server-data\resources" --all --json
```

- `--scan PATH` headless scan
- `--out DIR` write the three report files
- `--all` include disabled folders
- `--json` machine-readable report on stdout
- `-q` one summary line
- `--version`

Exit codes: `0` scan completed, `1` no resources found, `2` bad folder or
refused output folder.

Output files:

| file | purpose |
| --- | --- |
| `fxapk_missing.sql` | review-only CREATE statements, split into active gaps and framework-scoped tables |
| `fxapk_report.md` | stats, gap tables, scopes, column gaps, resource status, dynamic refs |
| `fxapk_report.json` | same data for tooling, including per-column evidence kinds |

## Confidence

| tier | meaning | scaffold |
| --- | --- | --- |
| `HIGH` | `CREATE` seen, or full `INSERT (columns)` | real `CREATE TABLE` with inferred types |
| `MED` | columns mined from `SELECT`/`UPDATE`/`WHERE` or row field reads | real `CREATE TABLE` |
| `LOW` | table name only, no usable columns | commented `CREATE` + note |
| `NONE` | no table name recoverable | not scaffolded |

Types are inferred from collected evidence and column names. Keys, indexes,
defaults, nullability and collations need a human pass. The scaffold is a
draft, not a migration.

## Safety

- Opens files read-only. Never writes inside the scanned resources tree; the
  exporter refuses an output folder that sits under the scan root.
- `export` writes only `fxapk_missing.sql`, `fxapk_report.md` and
  `fxapk_report.json` into the folder you choose.
- Does not read or log database credentials, and never opens a socket.
- FXAP/escrowed scripts are reported as opaque; the scanner does not unload,
  decrypt or bypass them.
- Skips `node_modules`, `.git`, `dist`, `build`, `cache`, `stream`, frontend
  folders (`web`, `ui`, `html`, `public`, `assets`, `nui`), hidden folders and
  generated output.

## Build

Python 3.10+ with tkinter (included in the standard Windows installer).

```bat
python -m unittest discover -s tests -v
build_exe.bat
```

Produces `dist\fxapK.exe`, windowed, asInvoker, icon and version resource
stamped.

## Files

```
fxapk.py           entry: GUI default, headless --scan
fxapk_ui.py        terminal shell, command parser, scan worker
fxapk_scan.py      resource walker, scope wiring, gap classification
fxapk_luacode.py   Lua/JS branch, guard, field-read and parameter mining
fxapk_sql.py       SQL parser, type inference, scaffold/report builders
fxapk_model.py     dataclasses and scope helpers
fxapk.spec         PyInstaller build
fxapk_version.txt  exe version resource
tests/             scanner, inference and scope tests
```
