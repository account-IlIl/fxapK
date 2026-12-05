"""fxapK - static resource scanner.

Walks a FiveM resources tree, reads manifests and readable scripts, pulls SQL
out of string literals and .sql files, and marks every table that has no
CREATE anywhere in the pack. No database connection, no network, no writes.
"""
import codecs
import os
import re
import time
from datetime import datetime

import fxapk_luacode as code
import fxapk_model as model
import fxapk_sql as sql

CODE_EXTS = {".lua", ".js", ".ts"}
SQL_EXTS = {".sql"}
DOC_EXTS = {".md", ".txt"}
MANIFESTS = ("fxmanifest.lua", "__resource.lua")
SKIP_DIRS = {
    "node_modules", ".git", ".github", "__pycache__", ".vs", "dist", "build",
    "cache", "stream", "web", "ui", "html", "public", "assets", "nui",
    "fxapk-out", "venv", ".venv",
}
DISABLED_DIRS = {"[disabled]", "[unused]", "[old]", "[archive]", "[backup]"}
DRIVER_KEYS = ("oxmysql", "mysql-async", "ghmattimysql")
FRAMEWORK_KEYS = {
    "es_extended": "ESX",
    "esx_": "ESX",
    "esx.": "ESX",
    "qb-core": "QBCore",
    "qbcore": "QBCore",
    "qbx_core": "QBox",
    "ox_core": "Ox",
    "vrp": "vRP",
}

MAX_RESOURCES = 5000
MAX_FILES_PER_RESOURCE = 4000
MAX_BYTES_PER_RESOURCE = 64 * 1024 * 1024
MAX_CODE_FILE = 2 * 1024 * 1024
MAX_SQL_FILE = 8 * 1024 * 1024
MAX_DOC_FILE = 1024 * 1024
MAX_DEPTH = 10

RE_FENCE = re.compile(
    r"```[ \t]*(?:sql|mysql|mariadb)?[ \t]*\r?\n(.*?)```", re.I | re.S)
RE_DOC_CREATE = re.compile(
    r"\bCREATE\s+(?:TEMPORARY\s+)?TABLE\b[\s\S]{0,4000}?;", re.I)
RE_SQL_WORD = re.compile(
    r"\b(SELECT|INSERT|UPDATE|DELETE|REPLACE|CREATE|ALTER|TRUNCATE)\b", re.I)
# A string only counts as SQL when it *starts* like a statement. Log lines
# such as "MySQL Update Error" and bundled frontend text must not pass.
RE_SQL_LEAD = re.compile(
    r"^\s*(?:"
    r"SELECT\b|"
    r"INSERT\s+(?:IGNORE\s+)?INTO\b|"
    r"REPLACE\s+INTO\b|"
    r"UPDATE\s+\S+\s+SET\b|"
    r"DELETE\s+FROM\b|"
    r"CREATE\s+(?:TEMPORARY\s+)?TABLE\b|"
    r"ALTER\s+TABLE\b|"
    r"TRUNCATE\s+(?:TABLE\s+)?\S+|"
    r"DROP\s+TABLE\b|"
    r"SHOW\s+(?:TABLES|COLUMNS|INDEX)\b"
    r")", re.I)


class Lit:
    __slots__ = ("text", "start", "end", "dynamic")

    def __init__(self, text, start=0, end=0, dynamic=False):
        self.text = text
        self.start = start
        self.end = end
        self.dynamic = dynamic


# --------------------------------------------------------------------------
# File helpers
# --------------------------------------------------------------------------
def read_text_file(path, limit):
    with open(path, "rb") as fh:
        raw = fh.read(limit + 1)
    truncated = len(raw) > limit
    if truncated:
        raw = raw[:limit]
    if raw.startswith(codecs.BOM_UTF8):
        text = raw.decode("utf-8-sig", "replace")
    elif raw.startswith(codecs.BOM_UTF16_LE) or raw.startswith(codecs.BOM_UTF16_BE):
        text = raw.decode("utf-16", "replace")
    else:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("cp1252", "replace")
    return text, raw, len(raw), truncated


def is_escrow_raw(raw):
    head = raw[:160]
    if head.startswith(b"FXAP") or b"FXAP" in head[:48]:
        return True
    # FXAP payloads are binary; a readable Lua script never carries this
    # many NULs in its first block.
    return raw[:512].count(b"\x00") > 16


def iter_resources(root, cancel=None, errors=None, include_disabled=False):
    found = []
    root = os.path.abspath(root)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        if cancel is not None and cancel.is_set():
            break
        rel = os.path.relpath(dirpath, root)
        depth = 0 if rel == "." else rel.count(os.sep) + 1
        if depth > MAX_DEPTH:
            dirnames[:] = []
            continue
        dirnames[:] = sorted(
            d for d in dirnames
            if d.lower() not in SKIP_DIRS and not d.startswith("."))
        if not include_disabled:
            dirnames[:] = [d for d in dirnames if d.lower() not in DISABLED_DIRS]
        lower = {f.lower() for f in filenames}
        manifest = next((m for m in MANIFESTS if m in lower), None)
        if manifest:
            found.append((dirpath, manifest))
            dirnames[:] = []
            if len(found) >= MAX_RESOURCES:
                if errors is not None:
                    errors.append("resource cap reached (%d)" % MAX_RESOURCES)
                break
    return found


def manifest_deps(text):
    deps = set()
    for m in re.finditer(
            r"\bdependenc(?:y|ies)\s*[\(\{]\s*(['\"])(.*?)\1", text, re.I):
        deps.add(m.group(2).strip())
    for block in re.findall(r"\bdependencies\s*\{(.*?)\}", text, re.I | re.S):
        for item in re.findall(r"['\"]([^'\"]+)['\"]", block):
            deps.add(item.strip())
    return {d for d in deps if d}


# --------------------------------------------------------------------------
# Lua / JS string extraction
# --------------------------------------------------------------------------
def _unescape(ch):
    return {"n": "\n", "t": "\t", "r": "\r", "0": "\0"}.get(ch, ch)


def extract_lua_literals(src):
    lits = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c == "-" and i + 1 < n and src[i + 1] == "-":
            m = re.match(r"--\[(=*)\[", src[i:])
            if m:
                close = "]" + m.group(1) + "]"
                j = src.find(close, i + m.end())
                i = n if j < 0 else j + len(close)
            else:
                j = src.find("\n", i)
                i = n if j < 0 else j + 1
            continue
        if c in "'\"":
            quote = c
            j = i + 1
            buf = []
            while j < n:
                ch = src[j]
                if ch == "\\" and j + 1 < n:
                    buf.append(_unescape(src[j + 1]))
                    j += 2
                    continue
                if ch == quote:
                    break
                buf.append(ch)
                j += 1
            if j < n:
                lits.append(Lit("".join(buf), i, j + 1))
                i = j + 1
            else:
                i = n
            continue
        if c == "[":
            m = re.match(r"\[(=*)\[", src[i:])
            if m:
                close = "]" + m.group(1) + "]"
                start = i + m.end()
                j = src.find(close, start)
                if j < 0:
                    lits.append(Lit(src[start:], i, n))
                    i = n
                else:
                    lits.append(Lit(src[start:j], i, j + len(close)))
                    i = j + len(close)
                continue
        i += 1
    return lits


def extract_js_literals(src):
    lits = []
    i, n = 0, len(src)
    while i < n:
        c = src[i]
        if c == "/" and i + 1 < n and src[i + 1] == "/":
            j = src.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if c == "/" and i + 1 < n and src[i + 1] == "*":
            j = src.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        if c in "'\"`":
            quote = c
            j = i + 1
            buf = []
            dynamic = False
            while j < n:
                ch = src[j]
                if ch == "\\" and j + 1 < n:
                    buf.append(_unescape(src[j + 1]))
                    j += 2
                    continue
                if quote == "`" and ch == "$" and j + 1 < n and src[j + 1] == "{":
                    depth = 1
                    k = j + 2
                    while k < n and depth:
                        if src[k] == "{":
                            depth += 1
                        elif src[k] == "}":
                            depth -= 1
                        k += 1
                    buf.append("?")
                    dynamic = True
                    j = k
                    continue
                if ch == quote:
                    break
                buf.append(ch)
                j += 1
            if j < n:
                lits.append(Lit("".join(buf), i, j + 1, dynamic))
                i = j + 1
            else:
                i = n
            continue
        i += 1
    return lits


def merge_literals(src, lits, sep=r"\+"):
    out = []
    i = 0
    while i < len(lits):
        text = lits[i].text
        dynamic = lits[i].dynamic
        j = i
        while j + 1 < len(lits):
            between = src[lits[j].end:lits[j + 1].start]
            if re.fullmatch(r"\s*" + sep + r"\s*", between):
                text += lits[j + 1].text
                dynamic = dynamic or lits[j + 1].dynamic
                j += 1
            else:
                break
        out.append(Lit(text, lits[i].start, lits[j].end, dynamic))
        i = j + 1
    return out


def _is_sql(text):
    return (len(text) >= 8 and bool(RE_SQL_WORD.search(text))
            and bool(RE_SQL_LEAD.match(text)))


def _snippet(text, limit=160):
    text = re.sub(r"\s+", " ", text or "").strip()
    return text[:limit]


# --------------------------------------------------------------------------
# Hits, framework and driver detection
# --------------------------------------------------------------------------
def bump(hits, key, amount=1, cap=200):
    hits[key] = min(cap, hits.get(key, 0) + amount)


def scan_text_hits(text, res):
    low = text.lower()
    for key in DRIVER_KEYS:
        n = low.count(key)
        if n:
            bump(res.driver_hits, key, min(n, 40))
    for key, fw in FRAMEWORK_KEYS.items():
        n = low.count(key)
        if n:
            bump(res.framework_hits, fw, min(n, 40))


def pick_hit(hits):
    if not hits:
        return ""
    return sorted(hits.items(), key=lambda kv: (-kv[1], kv[0]))[0][0]


def pick_driver(hits):
    if not hits:
        return "unknown"
    ranked = sorted(hits.items(), key=lambda kv: (-kv[1], kv[0]))
    if len(ranked) > 1 and ranked[1][1] >= ranked[0][1] * 0.6:
        return "mixed"
    return ranked[0][0]


def summarise_frameworks(scores):
    if not scores:
        return "Standalone", []
    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    top = ranked[0][1]
    active = [name for name, score in ranked if score >= max(1, top * 0.25)]
    strong = [name for name, score in ranked if score >= top * 0.6]
    display = "Mixed" if len(strong) > 1 else ranked[0][0]
    return display, active


CORE_TABLES = {
    "ESX": {
        "users", "owned_vehicles", "user_accounts", "user_inventory", "jobs",
        "job_grades", "items", "licenses", "bans", "user_licenses",
        "addon_account", "addon_account_data", "addon_inventory",
        "addon_inventory_items", "datastore", "datastore_data",
        "society_moneywash", "phone_messages", "phone_calls", "phone_chats",
        "phone_contacts", "twitter_accounts", "twitter_tweets", "twitter_likes",
        "rented_vehicles", "properties", "property_sales",
    },
    "QBCore": {
        "players", "vehicles", "inventory", "bank_accounts", "jobs", "gangs",
        "items", "player_contacts", "phone_messages", "phone_calls",
        "phone_chats", "phone_contacts", "lapraces", "lapraces_records",
        "management_funds", "player_groups", "player_licenses",
    },
    "QBox": {
        "players", "vehicles", "inventory", "bank_accounts", "jobs", "gangs",
        "items", "player_contacts", "phone_messages", "phone_calls",
        "phone_chats", "phone_contacts", "lapraces", "lapraces_records",
        "management_funds", "player_groups", "player_licenses", "ox_inventory",
    },
    "Ox": {
        "ox_users", "ox_characters", "ox_vehicles", "ox_inventory", "ox_groups",
        "ox_accounts", "ox_accounts_transactions", "ox_licenses",
    },
    "vRP": {
        "vrp_users", "vrp_characters", "vrp_vehicles", "vrp_inventory",
        "vrp_homes", "vrp_business", "vrp_srv_data", "vrp_user_data",
        "vrp_user_ids", "vrp_user_moneys", "vrp_user_identity",
        "vrp_user_inventory", "vrp_user_licenses", "vrp_user_tattoos",
    },
}


def core_table_owners():
    """table -> set of frameworks that ship it."""
    owners = {}
    for framework, names in CORE_TABLES.items():
        for name in names:
            owners.setdefault(name, set()).add(framework)
    return owners


def core_tables_for(frameworks):
    out = set()
    for name in frameworks:
        out |= CORE_TABLES.get(name, set())
    return out


# --------------------------------------------------------------------------
# Scanning
# --------------------------------------------------------------------------
def doc_sql_blocks(text):
    blocks = []
    for m in RE_FENCE.finditer(text):
        body = m.group(1)
        if _is_sql(body):
            blocks.append(body)
    for m in RE_DOC_CREATE.finditer(text):
        body = m.group(0)
        if _is_sql(body):
            blocks.append(body)
    return blocks


def _merge_schema(res, schemas):
    for name, schema in schemas.items():
        cur = res.schema.get(name)
        if cur is None:
            res.schema[name] = schema
        else:
            cur.columns.update(schema.columns)
            if not cur.source:
                cur.source = schema.source


def _scan_resource(root, path, manifest_name, cancel=None):
    rel = os.path.relpath(path, root).replace("\\", "/")
    if rel == ".":
        rel = os.path.basename(path) or "root"
    res = model.Resource(rel, path)
    manifest_path = os.path.join(path, manifest_name)
    try:
        text, raw, size, truncated = read_text_file(manifest_path, 256 * 1024)
        res.files_scanned += 1
        res.bytes_scanned += size
        res.manifest = manifest_name
        scan_text_hits(text, res)
        for dep in manifest_deps(text):
            low = dep.lower()
            if "es_extended" in low or low.startswith("esx"):
                bump(res.framework_hits, "ESX", 8)
            elif low in ("qb-core", "qbcore"):
                bump(res.framework_hits, "QBCore", 8)
            elif low == "qbx_core":
                bump(res.framework_hits, "QBox", 8)
            elif low == "ox_core":
                bump(res.framework_hits, "Ox", 8)
            elif low == "vrp":
                bump(res.framework_hits, "vRP", 8)
            if low in DRIVER_KEYS:
                bump(res.driver_hits, low, 8)
        if is_escrow_raw(raw):
            res.escrowed = True
    except OSError as exc:
        res.errors.append("manifest: %s" % exc)

    name_low = res.name.lower()
    if name_low == "es_extended":
        bump(res.framework_hits, "ESX", 20)
    elif name_low in ("qb-core", "qbcore"):
        bump(res.framework_hits, "QBCore", 20)
    elif name_low == "qbx_core":
        bump(res.framework_hits, "QBox", 20)
    elif name_low == "ox_core":
        bump(res.framework_hits, "Ox", 20)
    elif name_low == "vrp":
        bump(res.framework_hits, "vRP", 20)

    for dirpath, dirnames, filenames in os.walk(path, followlinks=False):
        if cancel is not None and cancel.is_set():
            break
        dirnames[:] = sorted(
            d for d in dirnames
            if d.lower() not in SKIP_DIRS and not d.startswith("."))
        for filename in sorted(filenames):
            if cancel is not None and cancel.is_set():
                break
            if filename.lower() in MANIFESTS:
                continue
            ext = os.path.splitext(filename)[1].lower()
            if ext not in CODE_EXTS and ext not in SQL_EXTS and ext not in DOC_EXTS:
                continue
            if res.files_scanned >= MAX_FILES_PER_RESOURCE:
                res.truncated = True
                res.errors.append("file cap reached (%d)" % MAX_FILES_PER_RESOURCE)
                break
            if res.bytes_scanned >= MAX_BYTES_PER_RESOURCE:
                res.truncated = True
                res.errors.append("byte cap reached (%d MB)"
                                  % (MAX_BYTES_PER_RESOURCE // (1024 * 1024)))
                break
            full = os.path.join(dirpath, filename)
            rel_file = os.path.relpath(full, path).replace("\\", "/")
            limit = MAX_SQL_FILE if ext in SQL_EXTS else (
                MAX_DOC_FILE if ext in DOC_EXTS else MAX_CODE_FILE)
            try:
                text, raw, size, truncated = read_text_file(full, limit)
            except OSError as exc:
                if len(res.errors) < 8:
                    res.errors.append("%s: %s" % (rel_file, exc))
                continue
            res.files_scanned += 1
            res.bytes_scanned += size
            if truncated:
                res.truncated = True
                if len(res.errors) < 8:
                    res.errors.append("%s: read capped at %d KB"
                                      % (rel_file, limit // 1024))
            if ext in CODE_EXTS and is_escrow_raw(raw):
                res.escrowed = True
                if len(res.escrow_files) < 20:
                    res.escrow_files.append(rel_file)
                continue

            scan_text_hits(text, res)

            if ext in CODE_EXTS:
                is_lua = ext == ".lua"
                lits = extract_lua_literals(text) if is_lua \
                    else extract_js_literals(text)
                lits = merge_literals(text, lits, r"\.\." if is_lua else r"\+")
                masked = code.mask_code(text, js=not is_lua) if lits else ""
                helpers = code.helper_fields(text, masked) \
                    if (is_lua and lits) else {}
                for lit in lits:
                    if not _is_sql(lit.text):
                        continue
                    after = text[lit.end:lit.end + 64]
                    before = text[max(0, lit.start - 64):lit.start]
                    dynamic = lit.dynamic or bool(
                        re.match(r"\s*\.\.", after) or
                        re.search(r"\.\.\s*$", before))
                    if is_lua:
                        scope = code.scope_for(text, masked, lit.start,
                                               rel_file)
                    else:
                        scope = code.merge_scope(
                            code.path_scope(rel_file), set())
                    params = code.parse_params(text, lit.end)
                    tables, schemas, primary = sql.parse_sql_text_detail(
                        lit.text, rel_file, res.rel, allow_data=True,
                        scope=scope, params=params)
                    for ref in tables.values():
                        sql.add_ref(res.tables, ref)
                    _merge_schema(res, schemas)
                    if (primary and primary in res.tables
                            and re.match(r"^\s*SELECT\b", lit.text, re.I)):
                        target = res.tables[primary]
                        fields = code.harvest_result(
                            text, masked, lit.start, lit.end)
                        if helpers:
                            fields = code.apply_helpers(
                                text, lit.end, helpers, fields)
                        for column, flags in fields.items():
                            name = sql.clean_ident(column)
                            if not name:
                                continue
                            col = target.column(name, rel_file)
                            if "json" in flags:
                                col.json = True
                            for flag in flags:
                                if flag in ("int", "bool", "float", "hash",
                                            "datetime"):
                                    col.add_kind(flag)
                    if dynamic:
                        res.dynamic += 1
                        res.dynamic_refs.append(model.DynamicRef(
                            res.rel, rel_file, _snippet(lit.text)))
            elif ext in SQL_EXTS:
                if len(res.sql_files) < 200:
                    res.sql_files.append(rel_file)
                tables, schemas = sql.parse_sql_text(
                    text, rel_file, res.rel, allow_data=True)
                for ref in tables.values():
                    sql.add_ref(res.tables, ref)
                _merge_schema(res, schemas)
            else:
                blocks = doc_sql_blocks(text)
                if blocks:
                    if len(res.doc_sql) < 50:
                        res.doc_sql.append(rel_file)
                    for block in blocks:
                        tables, schemas = sql.parse_sql_text(
                            block, rel_file, res.rel, allow_data=True)
                        for ref in tables.values():
                            sql.add_ref(res.tables, ref)
                        _merge_schema(res, schemas)

    res.framework = pick_hit(res.framework_hits) or "Standalone"
    res.driver = pick_driver(res.driver_hits)
    return res


def _merge_global_schema(result):
    for res in result.resources:
        for name, schema in res.schema.items():
            cur = result.schema.get(name)
            if cur is None:
                result.schema[name] = model.TableSchema(
                    name, dict(schema.columns), schema.source, res.rel)
            else:
                cur.columns.update(schema.columns)


def _detect_versions(result):
    scores = {}
    drivers = {}
    for res in result.resources:
        for key, value in res.framework_hits.items():
            scores[key] = scores.get(key, 0) + value
        for key, value in res.driver_hits.items():
            drivers[key] = drivers.get(key, 0) + value
    result.framework, result.frameworks = summarise_frameworks(scores)
    if drivers:
        ranked = sorted(drivers.items(), key=lambda kv: (-kv[1], kv[0]))
        if len(ranked) > 1 and ranked[1][1] >= ranked[0][1] * 0.6:
            result.driver = "mixed"
        else:
            result.driver = ranked[0][0]
    elif any(r.sql_files for r in result.resources):
        result.driver = "SQL files only"
    else:
        result.driver = "unknown"
    result.core_tables = core_tables_for(result.frameworks)
    result.core_framework = core_table_owners()


def _ref_is_active(ref, active):
    labels = list(ref.scopes) or [""]
    return any(model.scope_is_active(label, active) for label in labels)


def _build_gaps(result):
    active = result.active_frameworks
    merged = {}

    for res in result.resources:
        for name, ref in res.tables.items():
            if name in result.schema:
                continue
            owners = result.core_framework.get(name) or set()
            if owners and owners & active:
                result.core_used.add(name)
                continue
            is_active = _ref_is_active(ref, active)
            if owners and not (owners & active):
                is_active = False
                for owner in sorted(owners):
                    ref.add_scope(owner, res.rel)
            item = merged.get(name)
            if item is None:
                copy = model.TableRef(name)
                copy.merge(ref)
                merged[name] = {"ref": copy, "active": is_active}
            else:
                item["ref"].merge(ref)
                item["active"] = item["active"] or is_active

    for name, item in merged.items():
        ref = item["ref"]
        if not item["active"]:
            # A core table owned only by a framework this server does not
            # run cannot really be unconditional here.
            owners = result.core_framework.get(name) or set()
            if owners and not (owners & active):
                ref.scopes.pop("", None)
                for owner in sorted(owners):
                    ref.add_scope(owner)
        target = result.gaps if item["active"] else result.inactive_gaps
        target[name] = ref

    seen = {}
    for res in result.resources:
        for name, ref in res.tables.items():
            schema = result.schema.get(name)
            if schema is None or not schema.columns:
                continue
            if name in result.core_tables:
                continue
            existing_lower = {c.lower() for c in schema.columns}
            for column in ref.columns:
                if column.lower() in existing_lower:
                    continue
                key = (name, column)
                gap = seen.get(key)
                if gap is None:
                    gap = model.ColumnGap(
                        name, column, res.rel, sorted(schema.columns))
                    seen[key] = gap
                    result.column_gaps.append(gap)
                elif res.rel not in gap.resource:
                    gap.resource += ", " + res.rel


def scan(root, progress=None, cancel=None, include_disabled=False):
    """Scan a resources folder. Returns a ScanResult; never raises for a
    missing resource, only for an invalid root."""
    root = os.path.abspath(root)
    if not os.path.isdir(root):
        raise NotADirectoryError(root)
    started_wall = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    t0 = time.monotonic()
    result = model.ScanResult(root=root)
    result.started = started_wall

    if progress:
        progress(-1, 0, "discovering resources")
    found = iter_resources(root, cancel, result.errors,
                           include_disabled=include_disabled)
    total = len(found)
    if progress:
        progress(0, total, "")

    for index, (path, manifest) in enumerate(found, 1):
        if cancel is not None and cancel.is_set():
            result.cancelled = True
            break
        try:
            res = _scan_resource(root, path, manifest, cancel)
        except Exception as exc:                  # one bad resource never kills the scan
            res = model.Resource(
                os.path.relpath(path, root).replace("\\", "/"), path)
            res.errors.append("scan: %s" % exc)
        result.resources.append(res)
        result.files_scanned += res.files_scanned
        result.bytes_scanned += res.bytes_scanned
        if progress:
            progress(index, total, res.rel)

    if cancel is not None and cancel.is_set():
        result.cancelled = True

    _merge_global_schema(result)
    _detect_versions(result)
    _build_gaps(result)
    result.escrowed = [r for r in result.resources if r.escrowed]
    for res in result.resources:
        result.dynamic.extend(res.dynamic_refs)
    result.elapsed = time.monotonic() - t0

    if not result.resources:
        result.errors.append(
            "no resources found - point at the folder that holds [qb], "
            "[standalone] and the other resource folders")
    elif not any(r.tables for r in result.resources):
        result.errors.append(
            "no database references found - scripts may be escrowed or use a "
            "wrapper fxapK cannot read")
    return result
