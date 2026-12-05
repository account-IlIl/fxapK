"""Schema-inference and framework-scope tests.

Fixtures are generated in a temp tree. Run from the project root:

    python -m unittest discover -s tests -v
"""
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import fxapk_luacode as code           # noqa: E402
import fxapk_model as model            # noqa: E402
import fxapk_scan as scanner           # noqa: E402
import fxapk_sql as sql                # noqa: E402

MANIFEST = "fx_version 'cerulean'\ngame 'gta5'\n"
ESX_MANIFEST = MANIFEST + "dependency 'es_extended'\n"
QB_MANIFEST = MANIFEST

ESX_MAIN = """
local rows = MySQL.query.await('SELECT * FROM users WHERE identifier = ?', { 'x' })
"""

ESX_BRANCH = """
if Framework.CurrentFramework == "ESX" then
    local rows = MySQL.query.await('SELECT id, label FROM esx_active WHERE citizenid = ?', { 'x' })
    print(rows[1].id)
else
    MySQL.query.await('SELECT * FROM qb_inactive WHERE license = ?', { 'x' })
end
"""

QB_SHOP = """
if GetResourceState('qb-core') ~= 'started' then return end

local function LoadHouses()
    if Framework.GetFrameworkName() ~= 'qb-core' then return end

    local result = MySQL.query.await('SELECT * FROM qb_houses', {})
    if result[1] ~= nil then
        for _, v in pairs(result) do
            local owned = false
            if tonumber(v.owned) == 1 then
                owned = true
            end
            local garage = v.garage ~= nil and json.decode(v.garage) or {}
            print(v.name, json.decode(v.coords), v.price, v.tier, owned, v.label)
        end
    end
end
"""

OUTFIT_SQL = """
CREATE TABLE IF NOT EXISTS `outfit_codes` (
  `id` INT NOT NULL AUTO_INCREMENT,
  `outfitid` VARCHAR(32) NOT NULL,
  PRIMARY KEY (`id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;
"""

OUTFIT_LUA = """
local rows = MySQL.query.await('SELECT outfitID FROM outfit_codes WHERE outfitID = ?', { 'x' })
print(rows[1].outfitID)
"""


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class ScopeFixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="fxapk-scope-"))
        cls.root = cls.tmp / "resources"

        esx_main = cls.root / "[esx]" / "esx_main"
        write(esx_main / "fxmanifest.lua", ESX_MANIFEST)
        write(esx_main / "server" / "main.lua", ESX_MAIN)

        esx_branch = cls.root / "[esx]" / "esx_branch"
        write(esx_branch / "fxmanifest.lua", ESX_MANIFEST)
        write(esx_branch / "server" / "main.lua", ESX_BRANCH)

        esx_outfits = cls.root / "[esx]" / "esx_outfits"
        write(esx_outfits / "fxmanifest.lua", ESX_MANIFEST)
        write(esx_outfits / "install.sql", OUTFIT_SQL)
        write(esx_outfits / "server" / "main.lua", OUTFIT_LUA)

        qb_shop = cls.root / "[qb]" / "qb_shop"
        write(qb_shop / "fxmanifest.lua", QB_MANIFEST)
        write(qb_shop / "server" / "main.lua", QB_SHOP)

        cls.result = scanner.scan(cls.root)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_active_framework(self):
        self.assertEqual(self.result.framework, "ESX")

    def test_active_gap_stays_active(self):
        self.assertIn("esx_active", self.result.gaps)
        self.assertNotIn("esx_active", self.result.inactive_gaps)
        ref = self.result.gaps["esx_active"]
        self.assertEqual(ref.columns.keys(), {"id", "label", "citizenid"})
        self.assertTrue(ref.columns["citizenid"].indexed)
        self.assertIn("ESX", ref.scopes)

    def test_branch_else_is_inactive(self):
        self.assertIn("qb_inactive", self.result.inactive_gaps)
        self.assertNotIn("qb_inactive", self.result.gaps)
        ref = self.result.inactive_gaps["qb_inactive"]
        self.assertIn("not-ESX", ref.scopes)
        self.assertIn("license", ref.columns)

    def test_guard_and_path_scope(self):
        self.assertIn("qb_houses", self.result.inactive_gaps)
        self.assertNotIn("qb_houses", self.result.gaps)
        ref = self.result.inactive_gaps["qb_houses"]
        self.assertIn("QBCore", ref.scopes)

    def test_field_harvest_and_json(self):
        ref = self.result.inactive_gaps["qb_houses"]
        for column in ("name", "label", "price", "tier", "owned", "coords",
                       "garage"):
            self.assertIn(column, ref.columns)
        self.assertTrue(ref.columns["coords"].json)
        self.assertTrue(ref.columns["garage"].json)
        self.assertEqual(ref.columns["owned"].kind, "int")

    def test_complete_create_from_evidence(self):
        ref = self.result.inactive_gaps["qb_houses"]
        text = sql.create_table_sql("qb_houses", ref)
        self.assertIn("CREATE TABLE IF NOT EXISTS `qb_houses`", text)
        self.assertIn("`coords` LONGTEXT", text)
        self.assertIn("/* JSON */", text)
        self.assertIn("`price` BIGINT", text)
        self.assertIn("PRIMARY KEY (`name`)", text)
        self.assertIn("ENGINE=InnoDB", text)

    def test_scaffold_splits_scopes(self):
        text = sql.build_scaffold(self.result, "2026-01-01 00:00:00")
        self.assertIn("INACTIVE FRAMEWORK REFERENCES", text)
        self.assertIn("CREATE TABLE IF NOT EXISTS `qb_houses`", text)
        self.assertIn("CREATE TABLE IF NOT EXISTS `qb_inactive`", text)
        self.assertIn("CREATE TABLE IF NOT EXISTS `esx_active`", text)

    def test_case_insensitive_column_gap(self):
        for gap in self.result.column_gaps:
            self.assertFalse(
                gap.table == "outfit_codes"
                and gap.column.lower() == "outfitid",
                "existing outfitid column must not be reported as a gap")

    def test_counts_include_inactive(self):
        counts = self.result.counts
        self.assertEqual(counts["gaps"], 1)
        self.assertEqual(counts["inactive_gaps"], 2)


class ParserUnit(unittest.TestCase):
    def test_alias_attribution(self):
        tables, _schemas, primary = sql.parse_sql_text_detail(
            "SELECT v.plate, v.model FROM vehicles v "
            "JOIN owners o ON o.citizenid = v.owner "
            "WHERE v.plate = ? AND o.citizenid = ?",
            params=["string", "string"])
        self.assertEqual(primary, "vehicles")
        vehicles = tables["vehicles"]
        self.assertIn("plate", vehicles.columns)
        self.assertIn("model", vehicles.columns)
        self.assertIn("owner", vehicles.columns)
        self.assertIn("plate", vehicles.keys)
        owners = tables["owners"]
        self.assertIn("citizenid", owners.columns)
        self.assertIn("citizenid", owners.keys)

    def test_insert_parameter_types(self):
        tables, _schemas, _primary = sql.parse_sql_text_detail(
            "INSERT INTO test_cars (id, price, label, mods, hash, active) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            params=["int", "int", "string", "json", "hash", "bool"])
        ref = tables["test_cars"]
        self.assertEqual(ref.columns["price"].kind, "int")
        self.assertEqual(ref.columns["label"].kind, "string")
        self.assertTrue(ref.columns["mods"].json)
        self.assertEqual(ref.columns["hash"].kind, "hash")
        self.assertEqual(ref.columns["active"].kind, "bool")
        created = sql.create_table_sql("test_cars", ref)
        self.assertIn("`mods` LONGTEXT", created)
        self.assertIn("`hash` VARCHAR(64)", created)
        self.assertIn("`active` TINYINT(1)", created)

    def test_literal_types_in_values(self):
        tables, _schemas, _primary = sql.parse_sql_text_detail(
            "INSERT INTO literals (a, b, c, d, e) VALUES "
            "(1, 2.5, 'text', json.encode(x), GetHashKey('adder'))")
        cols = tables["literals"].columns
        self.assertEqual(cols["a"].kind, "int")
        self.assertEqual(cols["b"].kind, "float")
        self.assertEqual(cols["c"].kind, "string")
        self.assertTrue(cols["d"].json)
        self.assertEqual(cols["e"].kind, "hash")

    def test_upsert_columns_harvested(self):
        tables, _schemas, _primary = sql.parse_sql_text_detail(
            "INSERT INTO upsert_rows (plate, state) VALUES (?, ?) "
            "ON DUPLICATE KEY UPDATE state = ?", params=["string", "int", "int"])
        ref = tables["upsert_rows"]
        self.assertIn("plate", ref.columns)
        self.assertIn("state", ref.columns)
        self.assertIn("UPSERT", ref.statements)

    def test_where_filter_becomes_index(self):
        tables, _schemas, _primary = sql.parse_sql_text_detail(
            "SELECT * FROM houses WHERE name = ? AND price > ?")
        ref = tables["houses"]
        self.assertIn("name", ref.keys)
        self.assertIn("price", ref.keys)
        self.assertTrue(ref.columns["name"].indexed)

    def test_json_name_fallback(self):
        self.assertEqual(sql.infer_type("mods"), "LONGTEXT")
        self.assertEqual(sql.infer_type("garage"), "VARCHAR(64)")

    def test_scope_guard(self):
        text = ("if GetResourceState('qb-core') ~= 'started' then return end\n"
                "local x = 1\n")
        masked = code.mask_code(text)
        self.assertEqual(code.scope_for(text, masked, len(text) - 1), "QBCore")

    def test_scope_branch(self):
        text = ('if Framework.CurrentFramework == "ESX" then\n'
                "    local a = 1\n"
                "else\n"
                "    local b = 2\n"
                "end\n")
        masked = code.mask_code(text)
        then_pos = text.index("local a")
        else_pos = text.index("local b")
        self.assertEqual(code.scope_for(text, masked, then_pos), "ESX")
        self.assertEqual(code.scope_for(text, masked, else_pos), "not-ESX")

    def test_scope_is_active(self):
        self.assertTrue(model.scope_is_active("", {"ESX"}))
        self.assertTrue(model.scope_is_active("ESX", {"ESX"}))
        self.assertFalse(model.scope_is_active("QBCore", {"ESX"}))
        self.assertTrue(model.scope_is_active("not-ESX", {"ESX"}) is False)
        self.assertFalse(model.scope_is_active("ESX+not-QBox", {"ESX", "QBox"}))

    def test_scope_summary(self):
        self.assertEqual(model.scope_summary(set()), "always")
        self.assertEqual(model.scope_summary({"ESX"}), "ESX")
        self.assertEqual(model.scope_summary({"ESX+not-QBox"}), "ESX + not-QBox")
        labels = {"", "QBCore", "QBox", "not-ESX", "ESX+not-QBox"}
        self.assertEqual(model.scope_summary(labels), "always (+4 scoped)")
        many = {"QBCore", "QBox", "not-ESX", "ESX+not-QBox", "not-Ox"}
        summary = model.scope_summary(many)
        self.assertIn("+2", summary)
        self.assertLessEqual(summary.count(","), 2)
        self.assertEqual(model.scope_summary({"QBCore", "QBCore+not-QBox"}),
                         "QBCore")

    def test_json_report_includes_inactive(self):
        tables, _schemas, _primary = sql.parse_sql_text_detail(
            "SELECT * FROM nowhere WHERE plate = ?", params=["string"])
        ref = tables["nowhere"]
        payload = sql._json_ref("nowhere", ref)
        self.assertEqual(payload["table"], "nowhere")
        self.assertIn("plate", payload["columns"])
        self.assertTrue(payload["sql"].startswith("CREATE TABLE"))


if __name__ == "__main__":
    unittest.main()
