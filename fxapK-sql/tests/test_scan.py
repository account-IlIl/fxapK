"""Scanner and output-builder tests.

Fixtures are generated in a temp tree so the repo stays free of fake FXAP
binaries and bracket-named folders. Run from the project root:

    python -m unittest discover -s tests -v
"""
import json
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fxapk_model as model          # noqa: E402
import fxapk_scan as scanner         # noqa: E402
import fxapk_sql as sql              # noqa: E402

MANIFEST = """fx_version 'cerulean'
game 'gta5'
"""

ESX_MANIFEST = """fx_version 'cerulean'
game 'gta5'
dependency 'es_extended'
"""

ALPHA_LUA = """
local rows = MySQL.query.await('SELECT id, label, price FROM alpha_widgets WHERE id = ?', { 1 })
MySQL.insert.await('INSERT INTO alpha_widgets (id, label, price) VALUES (?, ?, ?)', { 1, 'x', 5 })
"""

BETA_SQL = """
CREATE TABLE IF NOT EXISTS `beta_items` (
  `id` INT NOT NULL AUTO_INCREMENT,
  `label` VARCHAR(64) NOT NULL,
  `price` INT NOT NULL DEFAULT 0,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

BETA_LUA = """
MySQL.query.await('SELECT * FROM beta_items')
MySQL.update.await('UPDATE beta_items SET ghost_col = ? WHERE id = ?', { 1, 2 })
"""

GAMMA_LUA = """
local tbl = 'wheel_' .. GetConvar('wheel_id', '0')
MySQL.query.await('SELECT * FROM ' .. tbl)
MySQL.query.await('INSERT INTO ' .. tbl .. ' (id) VALUES (?)', { 1 })
"""

DOCS_README = """
# docs resource

```sql
CREATE TABLE `doc_table` (
  `id` INT NOT NULL AUTO_INCREMENT,
  `name` VARCHAR(64) NOT NULL,
  PRIMARY KEY (`id`)
);
```
"""

DOCS_LUA = """
MySQL.query.await('SELECT * FROM doc_table')
"""

JS_SERVER = """
const rows = MySQL.query('INSERT INTO js_logs (id, message) VALUES (?, ?)', [1, 'hello']);
"""

SQL_ONLY = """
CREATE TABLE `sql_only_table` (
  `id` INT NOT NULL AUTO_INCREMENT,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB;
"""

SYSTEM_LUA = """
MySQL.query.await('SELECT * FROM information_schema.COLUMNS')
MySQL.query.await('SELECT COUNT(*) FROM INFORMATION_SCHEMA.TABLES')
"""

ESX_LUA = """
MySQL.query.await('SELECT * FROM users')
"""

DEAD_LUA = """
MySQL.insert.await('INSERT INTO dead_table (id, note) VALUES (?, ?)', { 1, 'x' })
"""


def write(path, text, binary=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    if binary:
        path.write_bytes(text)
    else:
        path.write_text(text, encoding="utf-8")


class ScanFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="fxapk-test-"))
        cls.root = cls.tmp / "resources"

        alpha = cls.root / "[standalone]" / "alpha"
        write(alpha / "fxmanifest.lua", MANIFEST + "dependency 'oxmysql'\n")
        write(alpha / "server" / "main.lua", ALPHA_LUA)
        write(alpha / "ui" / "bundle.js",
              "const noise = 'Create \"?\"';\n"
              "const err = '^1 MySQL Update Error:';\n")

        beta = cls.root / "[standalone]" / "beta"
        write(beta / "fxmanifest.lua", MANIFEST)
        write(beta / "beta.sql", BETA_SQL)
        write(beta / "server" / "main.lua", BETA_LUA)

        gamma = cls.root / "[standalone]" / "gamma_dynamic"
        write(gamma / "fxmanifest.lua", MANIFEST)
        write(gamma / "server" / "main.lua", GAMMA_LUA)

        escrow = cls.root / "[standalone]" / "delta_escrow"
        write(escrow / "fxmanifest.lua", MANIFEST)
        write(escrow / "client" / "main.lua",
              b"FXAP" + b"\x00" * 64, binary=True)

        docs = cls.root / "[standalone]" / "docs_sql"
        write(docs / "fxmanifest.lua", MANIFEST)
        write(docs / "README.md", DOCS_README)
        write(docs / "server" / "main.lua", DOCS_LUA)

        js = cls.root / "[standalone]" / "js_resource"
        write(js / "fxmanifest.lua", MANIFEST)
        write(js / "server.js", JS_SERVER)

        sql_only = cls.root / "[standalone]" / "sql_only"
        write(sql_only / "fxmanifest.lua", MANIFEST)
        write(sql_only / "install.sql", SQL_ONLY)

        system = cls.root / "[standalone]" / "system_query"
        write(system / "fxmanifest.lua", MANIFEST)
        write(system / "server" / "main.lua", SYSTEM_LUA)

        esx = cls.root / "[esx]" / "esx_test"
        write(esx / "fxmanifest.lua", ESX_MANIFEST)
        write(esx / "server" / "main.lua", ESX_LUA)

        dead = cls.root / "[disabled]" / "dead"
        write(dead / "fxmanifest.lua", MANIFEST)
        write(dead / "server" / "main.lua", DEAD_LUA)

        cls.result = scanner.scan(cls.root)
        cls.result_all = scanner.scan(cls.root, include_disabled=True)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    # -- scan shape ----------------------------------------------------
    def test_resources_and_counts(self):
        counts = self.result.counts
        self.assertEqual(counts["resources"], 9)
        self.assertEqual(counts["with_sql"], 3)
        self.assertEqual(counts["gaps"], 2)
        self.assertEqual(counts["gap_columns"], 1)
        self.assertEqual(counts["escrowed"], 1)
        self.assertEqual(counts["core_used"], 1)

    def test_framework_and_driver(self):
        self.assertEqual(self.result.framework, "ESX")
        self.assertEqual(self.result.driver, "oxmysql")

    def test_no_scan_errors(self):
        self.assertEqual(self.result.errors, [])
        for resource in self.result.resources:
            self.assertEqual(resource.errors, [], resource.rel)

    # -- gaps ----------------------------------------------------------
    def test_high_confidence_gap(self):
        ref = self.result.gaps.get("alpha_widgets")
        self.assertIsNotNone(ref)
        self.assertEqual(ref.confidence, "HIGH")
        self.assertEqual(ref.columns.keys(), {"id", "label", "price"})
        self.assertIn("[standalone]/alpha", ref.resources)
        self.assertIn("INSERT", ref.statements)

    def test_js_gap(self):
        ref = self.result.gaps.get("js_logs")
        self.assertIsNotNone(ref)
        self.assertIn("message", ref.columns)

    def test_docs_sql_schema(self):
        self.assertIn("doc_table", self.result.schema)
        docs = self.result.resource("docs_sql")
        self.assertTrue(docs.doc_sql)
        self.assertTrue(docs.has_sql)
        self.assertNotIn("doc_table", self.result.gaps)

    def test_sql_file_schema(self):
        self.assertIn("beta_items", self.result.schema)
        beta = self.result.resource("beta")
        self.assertIn("beta.sql", beta.sql_files)
        self.assertTrue(beta.has_sql)

    def test_sql_only_schema(self):
        self.assertIn("sql_only_table", self.result.schema)
        self.assertNotIn("sql_only_table", self.result.gaps)

    def test_column_gap(self):
        self.assertEqual(len(self.result.column_gaps), 1)
        gap = self.result.column_gaps[0]
        self.assertEqual((gap.table, gap.column), ("beta_items", "ghost_col"))
        self.assertIn("beta", gap.resource)
        self.assertIn("label", gap.existing)

    def test_framework_core_skipped(self):
        self.assertIn("users", self.result.core_tables)
        self.assertIn("users", self.result.core_used)
        self.assertNotIn("users", self.result.gaps)

    def test_system_schema_ignored(self):
        for bad in ("COLUMNS", "TABLES", "STATISTICS"):
            self.assertNotIn(bad, self.result.gaps)
            self.assertNotIn(bad, self.result.schema)

    # -- dynamic, escrow, disabled ------------------------------------
    def test_dynamic_reference(self):
        self.assertGreaterEqual(len(self.result.dynamic), 2)
        gamma = [d for d in self.result.dynamic
                 if "gamma_dynamic" in d.resource]
        self.assertTrue(gamma)

    def test_frontend_noise_skipped(self):
        self.assertFalse([d for d in self.result.dynamic if "/ui/" in d.file])
        self.assertFalse([p for p in self.result.resources
                          if "ui" in p.sql_files])

    def test_escrow_reported_not_read(self):
        escrow = self.result.resource("delta_escrow")
        self.assertTrue(escrow.escrowed)
        self.assertTrue(escrow.escrow_files)
        self.assertEqual(escrow.tables, {})
        self.assertEqual(len(self.result.escrowed), 1)

    def test_disabled_skipped_by_default(self):
        self.assertNotIn("dead_table", self.result.gaps)
        self.assertIsNone(self.result.resource("dead_table"))

    def test_disabled_included_with_flag(self):
        self.assertIn("dead_table", self.result_all.gaps)
        self.assertEqual(self.result_all.gaps["dead_table"].confidence, "HIGH")
        self.assertEqual(self.result_all.counts["resources"], 10)

    # -- resources -----------------------------------------------------
    def test_resource_statuses(self):
        status = {r.name: sql.resource_status(self.result, r)
                  for r in self.result.resources}
        self.assertEqual(status["alpha"], "GAP")
        self.assertEqual(status["beta"], "COL GAP")
        self.assertEqual(status["delta_escrow"], "ESCROW")
        self.assertEqual(status["docs_sql"], "OK")
        self.assertEqual(status["system_query"], "NO DB")

    def test_resource_lookup(self):
        self.assertEqual(self.result.resource("alpha").name, "alpha")
        self.assertEqual(self.result.resource("[standalone]/alpha").name,
                         "alpha")
        self.assertIsNone(self.result.resource("does-not-exist"))

    # -- builders ------------------------------------------------------
    def test_scaffold_contents(self):
        text = sql.build_scaffold(self.result, "2026-01-01 00:00:00")
        self.assertIn("CREATE TABLE IF NOT EXISTS `alpha_widgets`", text)
        self.assertIn("`id` INT NOT NULL AUTO_INCREMENT", text)
        self.assertIn("`price` BIGINT NOT NULL DEFAULT 0", text)
        self.assertIn("PRIMARY KEY (`id`)", text)
        self.assertIn("-- ALTER TABLE `beta_items` ADD COLUMN `ghost_col`",
                      text)
        self.assertIn("REVIEW EVERY STATEMENT", text)
        self.assertIn("fxapK is static analysis", text)
        self.assertNotIn("CREATE TABLE IF NOT EXISTS `users`", text)
        # No trailing comma before the closing paren (invalid in MySQL).
        active = "\n".join(line for line in text.splitlines()
                           if not line.lstrip().startswith("--"))
        self.assertIsNone(re.search(r",\s*\)", active))

    def test_markdown_report(self):
        text = sql.build_markdown(self.result, "2026-01-01 00:00:00")
        self.assertIn("# fxapK report", text)
        self.assertIn("## Gap tables", text)
        self.assertIn("`alpha_widgets`", text)
        self.assertIn("## Column gaps", text)
        self.assertIn("## Dynamic references", text)
        self.assertIn("never connects to MySQL", text)

    def test_json_report(self):
        payload = json.loads(sql.dump_json(self.result, "2026-01-01 00:00:00"))
        self.assertEqual(payload["tool"], "fxapK")
        self.assertEqual(payload["version"], model.TOOL_VERSION)
        names = [gap["table"] for gap in payload["gaps"]]
        self.assertEqual(names, sorted(names, key=str.lower))
        self.assertIn("alpha_widgets", names)
        self.assertEqual(payload["column_gaps"][0]["column"], "ghost_col")
        self.assertTrue(payload["resources"])
        self.assertEqual(payload["stats"]["resources"], 9)

    def test_markdown_escapes_pipes(self):
        result = scanner.scan(self.root)
        result.gaps["odd|name"] = model.TableRef("odd|name")
        text = sql.build_markdown(result)
        self.assertIn("odd\\|name", text)


if __name__ == "__main__":
    unittest.main()
