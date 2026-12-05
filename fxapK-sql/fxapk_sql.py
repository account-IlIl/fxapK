"""fxapK - SQL parsing, schema inference and output builders.

Static analysis only. Nothing in this module opens a socket, a database
connection, or a file for writing; the caller owns the export step.

The parser reads SQL statements out of scripts and .sql files, then mines
the surrounding code for the evidence needed to synthesize a complete
CREATE TABLE: column names, literal types, JSON markers, keys and indexes.
"""
import json
import re
from datetime import datetime

import fxapk_luacode as code
import fxapk_model as model

_ID = r"[A-Za-z_][A-Za-z0-9_$]*"
_QUAL = r"(?:`?%s`?\.)?`?%s`?" % (_ID, _ID)

RE_CREATE = re.compile(
    r"\bCREATE\s+(?:TEMPORARY\s+)?TABLE\s+(?:IF\s+NOT\s+EXISTS\s+)?"
    r"(?P<table>" + _QUAL + r")\s*\(", re.I)
RE_ALTER = re.compile(
    r"\bALTER\s+TABLE\s+(?P<table>" + _QUAL + r")\s+ADD\s+"
    r"(?:COLUMN\s+)?(?:IF\s+NOT\s+EXISTS\s+)?(?P<column>" + _QUAL + r")", re.I)
RE_INSERT = re.compile(
    r"\b(?:INSERT|REPLACE)\s+(?:IGNORE\s+)?INTO\s+(?P<table>" + _QUAL + r")"
    r"\s*(?:\((?P<cols>[^)]*)\))?", re.I)
RE_INSERT_SET = re.compile(
    r"\b(?:INSERT|REPLACE)\s+(?:IGNORE\s+)?INTO\s+(?P<table>" + _QUAL + r")"
    r"\s+SET\s+(?P<sets>.*?)(?=\bON\s+DUPLICATE\b|$)", re.I | re.S)
RE_UPDATE = re.compile(
    r"\bUPDATE\s+(?P<table>" + _QUAL + r")\b(?:(?!\bSET\b).)*?\bSET\s+"
    r"(?P<sets>.*?)(?=\bWHERE\b|\bORDER\s+BY\b|\bLIMIT\b|$)", re.I | re.S)
RE_DELETE = re.compile(r"\bDELETE\s+FROM\s+(?P<table>" + _QUAL + r")", re.I)
RE_DELETE_JOIN = re.compile(
    r"\bDELETE\s+(?P<table>" + _QUAL + r")\s+FROM\s+", re.I)
RE_SELECT = re.compile(
    r"\bSELECT\s+(?P<cols>.*?)\s+FROM\s+(?P<table>" + _QUAL + r")"
    r"(?:\s+(?:AS\s+)?(?P<alias>[A-Za-z_]\w*))?",
    re.I | re.S)
RE_JOIN = re.compile(
    r"\bJOIN\s+(?P<table>" + _QUAL + r")"
    r"(?:\s+(?:AS\s+)?(?P<alias>[A-Za-z_]\w*))?", re.I)
RE_ADD_JOIN = re.compile(
    r"\b(?:LEFT|RIGHT|INNER|OUTER|CROSS)?\s*JOIN\s+(?P<table>" + _QUAL + r")"
    r"(?:\s+(?:AS\s+)?(?P<alias>[A-Za-z_]\w*))?", re.I)
RE_TRUNCATE = re.compile(
    r"\bTRUNCATE\s+(?:TABLE\s+)?(?P<table>" + _QUAL + r")", re.I)
RE_VALUES = re.compile(r"\bVALUES\b(?P<body>.*?)(?=\bON\s+DUPLICATE\b|$)",
                       re.I | re.S)
RE_ODKU = re.compile(r"\bON\s+DUPLICATE\s+KEY\s+UPDATE\b(?P<body>.*)$", re.I | re.S)
RE_PRIMARY_KEY = re.compile(
    r"\bPRIMARY\s+KEY\s*\((?P<cols>[^)]*)\)", re.I)
RE_UNIQUE_KEY = re.compile(
    r"\bUNIQUE\s+(?:KEY|INDEX)\s*(?:`?[A-Za-z_]\w*`?)?\s*\((?P<cols>[^)]*)\)",
    re.I)
RE_CMP = re.compile(
    r"(?:(?P<prefix>`?[A-Za-z_]\w*`?)\s*\.\s*)?"
    r"(?P<col>`?[A-Za-z_]\w*`?)\s*"
    r"(?P<op><=|>=|<>|!=|=|<|>|\bLIKE\b|\bIN\b|\bIS\b|\bBETWEEN\b)", re.I)
RE_JSON_EXTRACT = re.compile(
    r"\bJSON_EXTRACT\s*\(\s*(?:(?P<prefix>[A-Za-z_]\w*)\s*\.\s*)?"
    r"(?P<col>[A-Za-z_]\w*)\s*,", re.I)

RESERVED_COLUMNS = {
    "select", "from", "where", "and", "or", "set", "values", "value", "into",
    "table", "index", "key", "primary", "unique", "constraint", "foreign",
    "references", "null", "not", "default", "current_timestamp", "case", "when",
    "then", "else", "end", "as", "on", "join", "left", "right", "inner", "outer",
    "group", "order", "by", "limit", "offset", "having", "like", "in", "is",
    "between", "exists", "count", "sum", "avg", "max", "min", "distinct",
    "insert", "update", "delete", "replace", "create", "alter", "drop",
    "using", "asc", "desc", "true", "false", "null", "now", "rand", "dual",
}

ALIAS_STOP = {
    "where", "set", "on", "left", "right", "inner", "outer", "cross", "join",
    "order", "group", "limit", "values", "using", "as", "select", "union",
    "having", "for", "and", "or", "not", "straight_join", "force", "ignore",
    "use", "partition", "lock", "share", "mode", "offset", "returning",
}

CLAUSE_STOPS = {
    "where": ("group by", "order by", "limit", "having", "on duplicate"),
    "group by": ("order by", "limit", "having"),
    "order by": ("limit",),
    "having": ("order by", "limit"),
}

MONEY_WORDS = (
    "price", "money", "cash", "bank", "amount", "balance", "payment", "salary",
    "cost", "fee", "income", "payout", "reward", "budget", "funds",
)
INT_WORDS = (
    "count", "quantity", "qty", "weight", "slot", "slots", "size", "number",
    "level", "xp", "score", "stock", "rep", "tier", "grade", "state", "owned",
    "stored", "mileage", "health", "armor", "hunger", "thirst", "capacity",
)
BOOL_WORDS = (
    "active", "enabled", "disabled", "deleted", "locked", "online", "dirty",
    "verified", "banned", "paid", "claimed", "used",
)
JSON_WORDS = (
    "mods", "charinfo", "position", "coords", "inventory", "metadata",
    "skin", "appearance", "clothing", "tattoos", "decorations", "attachments",
    "properties", "licenses", "components", "damage", "options", "settings",
    "blob", "payload", "extra",
)
STRING_WORDS = (
    "citizenid", "license", "identifier", "steamid", "steam", "discord",
    "discordid", "owner", "ownerid", "steamhex", "license2", "xblid", "liveid",
    "garage",
)


def strip_comments(sql):
    """Remove SQL comments without touching quoted text."""
    out = []
    i, n = 0, len(sql)
    quote = None
    while i < n:
        c = sql[i]
        if quote:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(sql[i + 1])
                i += 2
                continue
            if c == quote:
                quote = None
            i += 1
            continue
        if c in "'\"`":
            quote = c
            out.append(c)
            i += 1
            continue
        if c == "-" and i + 1 < n and sql[i + 1] == "-":
            j = sql.find("\n", i)
            i = n if j < 0 else j
            out.append(" ")
            continue
        if c == "#":
            j = sql.find("\n", i)
            i = n if j < 0 else j
            out.append(" ")
            continue
        if c == "/" and i + 1 < n and sql[i + 1] == "*":
            j = sql.find("*/", i + 2)
            i = n if j < 0 else j + 2
            out.append(" ")
            continue
        out.append(c)
        i += 1
    return "".join(out)


def split_top_level(text, sep=","):
    parts, buf = [], []
    depth = 0
    quote = None
    i = 0
    while i < len(text):
        c = text[i]
        if quote:
            buf.append(c)
            if c == "\\" and i + 1 < len(text):
                buf.append(text[i + 1])
                i += 2
                continue
            if c == quote:
                quote = None
            i += 1
            continue
        if c in "'\"`":
            quote = c
            buf.append(c)
            i += 1
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth = max(0, depth - 1)
        if c == sep and depth == 0:
            parts.append("".join(buf).strip())
            buf = []
            i += 1
            continue
        buf.append(c)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def find_matching_paren(text, open_idx):
    depth = 0
    quote = None
    i = open_idx
    while i < len(text):
        c = text[i]
        if quote:
            if c == "\\":
                i += 2
                continue
            if c == quote:
                quote = None
        elif c in "'\"`":
            quote = c
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def clean_ident(raw):
    if not raw:
        return ""
    token = raw.strip().strip("`\"'[] \t\r\n")
    if "." in token:
        token = token.rsplit(".", 1)[-1].strip("`\"'[] ")
    if re.fullmatch(_ID, token):
        low = token.lower()
        if low in RESERVED_COLUMNS:
            return ""
        return token
    return ""


SYSTEM_SCHEMAS = {"information_schema", "mysql", "performance_schema", "sys"}
SYSTEM_TABLES = {"dual"}


def clean_table(raw):
    """Table names only. Drops information_schema/mysql system queries."""
    if not raw:
        return ""
    token = raw.strip().strip("`\"'[] \t\r\n")
    parts = [p.strip().strip("`\"'[] ") for p in token.split(".") if p.strip()]
    if len(parts) >= 2 and parts[-2].lower() in SYSTEM_SCHEMAS:
        return ""
    name = parts[-1] if parts else ""
    if not re.fullmatch(_ID, name):
        return ""
    if name.lower() in SYSTEM_TABLES:
        return ""
    return name


def make_ref(table, source="", resource="", confidence="LOW", statement="",
             scope=""):
    ref = model.TableRef(table)
    ref.confidence = confidence
    if source:
        ref.sources.add(source)
    if resource:
        ref.resources.add(resource)
    if statement:
        ref.statements.add(statement)
    ref.add_scope(scope or "", resource)
    return ref


def add_ref(mapping, ref):
    if not ref or not ref.name:
        return
    cur = mapping.get(ref.name)
    if cur is None:
        mapping[ref.name] = ref
    else:
        cur.merge(ref)


def parse_column_list(text):
    out = []
    for part in split_top_level(text):
        name = clean_ident(part)
        if name:
            out.append(name)
    return out


def parse_set_pairs(text):
    """[(column, rhs expression)] from a SET / ON DUPLICATE list."""
    out = []
    for part in split_top_level(text):
        if "=" not in part:
            continue
        left, right = part.split("=", 1)
        name = clean_ident(left)
        if name:
            out.append((name, right.strip()))
    return out


def parse_set_columns(text):
    return [name for name, _ in parse_set_pairs(text)]


def parse_select_columns(text):
    out = []
    expr = re.sub(r"^\s*(?:DISTINCT|ALL)\s+", "", text, flags=re.I)
    for part in split_top_level(expr):
        item = part.strip()
        if not item or "*" in item:
            continue
        item = re.split(r"\s+AS\s+", item, flags=re.I)[0].strip()
        token = item.split()[0] if item else ""
        name = clean_ident(token)
        if name:
            out.append(name)
    return out


def parse_create_columns(body):
    columns = {}
    for part in split_top_level(body):
        part = part.strip()
        if not part:
            continue
        low = part.lower()
        if re.match(r"^(primary|unique|key|index|constraint|foreign|check|"
                    r"fulltext|spatial)\b", low):
            continue
        m = re.match(
            r"^`?([A-Za-z_][A-Za-z0-9_$]*)`?\s+"
            r"([A-Za-z]+(?:\s*\([^)]*\))?(?:\s+unsigned)?(?:\s+zerofill)?)",
            part, re.I)
        if not m:
            continue
        name = m.group(1)
        if name.lower() in RESERVED_COLUMNS:
            continue
        columns[name] = m.group(2).strip()
    return columns


# --------------------------------------------------------------------------
# Statement analysis
# --------------------------------------------------------------------------
def _table_alias_map(stmt):
    aliases = {}
    primary = ""
    for match in re.finditer(
            r"\b(?:FROM|JOIN|UPDATE|INTO)\s+(?P<table>" + _QUAL + r")"
            r"(?:\s+(?:AS\s+)?(?P<alias>[A-Za-z_]\w*))?", stmt, re.I):
        table = clean_table(match.group("table"))
        if not table:
            continue
        alias = (match.group("alias") or "").strip("`")
        if alias and alias.lower() in ALIAS_STOP:
            alias = ""
        aliases[table.lower()] = table
        if alias:
            aliases[alias.lower()] = table
        if not primary:
            primary = table
    return aliases, primary


def _resolve(prefix, column, aliases, primary):
    name = clean_ident(column)
    if not name:
        return ""
    if prefix:
        key = prefix.strip("`").lower()
        if key in aliases:
            return aliases[key]
        if key == primary.lower():
            return primary
        return ""
    return primary


def _add_columns(tables, table, columns, source, scope, resource, role,
                 flags=None):
    if not table or not columns:
        return
    ref = tables.get(table)
    if ref is None:
        ref = make_ref(table, source, resource, "MED", "", scope)
        tables[table] = ref
    ref.add_scope(scope or "", resource)
    for name, payload in columns:
        col = ref.column(name, source)
        if role == "key":
            ref.keys.add(name)
            col.indexed = True
        if flags:
            if "json" in flags:
                col.json = True
            for flag in flags:
                if flag in ("int", "bool", "float", "string", "json", "hash",
                            "datetime"):
                    col.add_kind(flag, 3 if flag == "json" else 1)


def _columns_in(text, aliases, primary, source, scope, resource, tables,
                role="read"):
    if not text:
        return
    for match in RE_CMP.finditer(text):
        column = match.group("col")
        table = _resolve(match.group("prefix"), column, aliases, primary)
        name = clean_ident(column)
        if table and name:
            _add_columns(tables, table, [(name, None)], source, scope,
                         resource, role)
    # Columns on the right side of a comparison or join are still columns:
    # ON o.citizenid = v.owner must credit vehicles.owner.
    for match in re.finditer(
            r"\b(?P<prefix>[A-Za-z_]\w*)\s*\.\s*(?P<col>[A-Za-z_]\w*)", text):
        prefix = match.group("prefix").lower()
        if prefix not in aliases:
            continue
        table = aliases[prefix]
        name = clean_ident(match.group("col"))
        if table and name:
            _add_columns(tables, table, [(name, None)], source, scope,
                         resource, "read")
    for match in RE_JSON_EXTRACT.finditer(text):
        table = _resolve(match.group("prefix"), match.group("col"), aliases,
                         primary)
        name = clean_ident(match.group("col"))
        if table and name:
            _add_columns(tables, table, [(name, {"json"})], source, scope,
                         resource, "read")


def _ident_list(text):
    out = []
    for part in split_top_level(text or ""):
        token = re.sub(r"\s+(?:ASC|DESC)\s*$", "", part.strip(), flags=re.I)
        token = token.split()[0] if token else ""
        name = clean_ident(token)
        if name:
            out.append(name)
    return out


def _clause(stmt, keyword, stops):
    match = re.search(r"\b" + keyword + r"\b", stmt, re.I)
    if not match:
        return ""
    start = match.end()
    end = len(stmt)
    tail = stmt[start:]
    for stop in stops:
        found = re.search(r"\b" + stop + r"\b", tail, re.I)
        if found and found.start() < end - start:
            end = start + found.start()
    return stmt[start:end].strip()


def _kind_for(expr, params, cursor):
    value = (expr or "").strip()
    if value in ("?", "%s") or value.startswith((":", "@")):
        if cursor[0] < len(params):
            kind = params[cursor[0]]
            cursor[0] += 1
            return kind
        return ""
    if re.match(r"^\(\s*SELECT\b", value, re.I):
        return ""
    return code.value_kind(value)


def _apply_values(ref, stmt, cols, params):
    """Type evidence from INSERT ... VALUES (...) rows."""
    if not cols:
        return
    values = RE_VALUES.search(stmt)
    if not values:
        return
    body = values.group("body").strip()
    cursor = [0]
    for row in split_top_level(body):
        row = row.strip()
        if not (row.startswith("(") and row.endswith(")")):
            continue
        inner = row[1:-1]
        args = split_top_level(inner)
        for index, column in enumerate(cols):
            if index >= len(args):
                break
            kind = _kind_for(args[index], params, cursor)
            col = ref.column(column)
            if kind:
                col.add_kind(kind)
            if kind in ("json", "hash", "datetime"):
                if kind == "json":
                    col.json = True


def _apply_odku(ref, stmt, params, cursor):
    match = RE_ODKU.search(stmt)
    if not match:
        return
    ref.statements.add("UPSERT")
    for column, expr in parse_set_pairs(match.group("body")):
        kind = _kind_for(expr, params, cursor)
        col = ref.column(column)
        if kind:
            col.add_kind(kind)
        if kind == "json":
            col.json = True


def _where_columns(stmt, aliases, primary, source, scope, resource, tables,
                   keyword="WHERE", role="key"):
    stops = CLAUSE_STOPS.get(keyword.lower(), ("order by", "limit"))
    segment = _clause(stmt, keyword, stops)
    if segment:
        _columns_in(segment, aliases, primary, source, scope, resource, tables,
                    role)


def _analyze_statement(stmt, source, resource, allow_data, scope, params,
                       tables, schemas):
    stmt = stmt.strip()
    if not stmt:
        return
    aliases, primary = _table_alias_map(stmt)

    create = RE_CREATE.search(stmt)
    if create:
        table = clean_table(create.group("table"))
        if table:
            open_idx = stmt.find("(", create.end() - 1)
            close_idx = find_matching_paren(stmt, open_idx) if open_idx >= 0 \
                else -1
            if close_idx > open_idx:
                body = stmt[open_idx + 1:close_idx]
                columns = parse_create_columns(body)
                ref = make_ref(table, source, resource, "HIGH", "CREATE", scope)
                for name in columns:
                    ref.column(name, source)
                for match in RE_PRIMARY_KEY.finditer(body):
                    for name in parse_column_list(match.group("cols")):
                        ref.pks.add(name)
                for match in RE_UNIQUE_KEY.finditer(body):
                    for name in parse_column_list(match.group("cols")):
                        ref.unique.add(name)
                add_ref(tables, ref)
                existing = schemas.get(table)
                if existing is None:
                    schemas[table] = model.TableSchema(
                        table, dict(columns), source, resource)
                else:
                    existing.columns.update(columns)

    alter = RE_ALTER.search(stmt)
    if alter:
        table = clean_table(alter.group("table"))
        column = clean_ident(alter.group("column"))
        if table and column and column.lower() not in {
                "index", "key", "constraint", "primary", "unique", "foreign",
                "check", "fulltext", "spatial"}:
            ref = make_ref(table, source, resource, "MED", "ALTER", scope)
            ref.column(column, source)
            add_ref(tables, ref)
            schema = schemas.setdefault(
                table, model.TableSchema(table, {}, source, resource))
            schema.columns.setdefault(column, "")

    if not allow_data:
        return

    inserted = False
    insert = RE_INSERT.search(stmt)
    if insert:
        table = clean_table(insert.group("table"))
        if table:
            cols = parse_column_list(insert.group("cols") or "")
            ref = make_ref(table, source, resource,
                           "HIGH" if cols else "MED", "INSERT", scope)
            ref.inserts += 1
            for name in cols:
                ref.column(name, source)
            _apply_values(ref, stmt, cols, params)
            cursor = [0]
            _apply_odku(ref, stmt, params, cursor)
            add_ref(tables, ref)
            inserted = True
            _where_columns(stmt, aliases, table, source, scope, resource,
                           tables)

    insert_set = None if inserted else RE_INSERT_SET.search(stmt)
    if insert_set:
        table = clean_table(insert_set.group("table"))
        if table:
            ref = make_ref(table, source, resource, "MED", "INSERT", scope)
            ref.inserts += 1
            cursor = [0]
            for column, expr in parse_set_pairs(insert_set.group("sets")):
                ref.column(column, source)
                kind = _kind_for(expr, params, cursor)
                if kind:
                    ref.column(column).add_kind(kind)
                if kind == "json":
                    ref.column(column).json = True
            _apply_odku(ref, stmt, params, cursor)
            add_ref(tables, ref)
            inserted = True

    update = None if inserted else RE_UPDATE.search(stmt)
    if update:
        table = clean_table(update.group("table"))
        if table:
            ref = make_ref(table, source, resource, "MED", "UPDATE", scope)
            cursor = [0]
            for column, expr in parse_set_pairs(update.group("sets")):
                ref.column(column, source)
                kind = _kind_for(expr, params, cursor)
                if kind:
                    ref.column(column).add_kind(kind)
                if kind == "json":
                    ref.column(column).json = True
            add_ref(tables, ref)
            _where_columns(stmt, aliases, table, source, scope, resource,
                           tables)

    delete = RE_DELETE.search(stmt)
    if delete:
        table = clean_table(delete.group("table"))
        if table:
            ref = make_ref(table, source, resource, "MED", "DELETE", scope)
            ref.deleted += 1
            add_ref(tables, ref)
            _where_columns(stmt, aliases, table, source, scope, resource,
                           tables)
    delete_join = RE_DELETE_JOIN.search(stmt)
    if delete_join:
        table = clean_table(delete_join.group("table"))
        if table:
            add_ref(tables, make_ref(table, source, resource, "MED", "DELETE",
                                     scope))

    select = RE_SELECT.search(stmt)
    if select and not inserted:
        table = clean_table(select.group("table"))
        if table:
            ref = make_ref(table, source, resource, "MED", "SELECT", scope)
            ref.reads += 1
            alias = (select.group("alias") or "").strip("`")
            if alias and alias.lower() in ALIAS_STOP:
                alias = ""
            local_aliases = dict(aliases)
            local_aliases[table.lower()] = table
            if alias:
                local_aliases[alias.lower()] = table
            selected = select.group("cols") or ""
            for part in split_top_level(selected):
                if "*" in part or "(" in part:
                    continue
                part = re.split(r"\s+AS\s+", part, flags=re.I)[0].strip()
                tokens = part.split()
                token = tokens[0] if tokens else ""
                prefix = None
                if "." in token:
                    prefix, token = token.rsplit(".", 1)
                name = clean_ident(token)
                owner = _resolve(prefix, name, local_aliases, table)
                if owner == table and name:
                    ref.column(name, source)
            add_ref(tables, ref)
            _where_columns(stmt, local_aliases, table, source, scope, resource,
                           tables)
            for keyword in ("GROUP BY", "ORDER BY", "HAVING"):
                segment = _clause(stmt, keyword.replace(" ", r"\s+"),
                                  CLAUSE_STOPS.get(keyword.lower(), ()))
                for name in _ident_list(segment):
                    ref.column(name, source)

    for match in RE_ADD_JOIN.finditer(stmt):
        table = clean_table(match.group("table"))
        if not table:
            continue
        alias = (match.group("alias") or "").strip("`")
        if alias and alias.lower() in ALIAS_STOP:
            alias = ""
        ref = make_ref(table, source, resource, "MED", "JOIN", scope)
        add_ref(tables, ref)
        on = _clause(stmt, "ON", ("join", "where", "group by", "order by",
                                  "limit", "having"))
        if on:
            _columns_in(on, aliases, table, source, scope, resource, tables,
                        "key")
        where = _clause(stmt, "WHERE", CLAUSE_STOPS["where"])
        if where:
            _columns_in(where, aliases, table, source, scope, resource, tables,
                        "key")

    truncate = RE_TRUNCATE.search(stmt)
    if truncate:
        table = clean_table(truncate.group("table"))
        if table:
            add_ref(tables, make_ref(table, source, resource, "MED",
                                     "TRUNCATE", scope))


def parse_sql_text_detail(text, source="", resource="", allow_data=True,
                          scope="", params=None):
    """Return (tables, schemas, primary table) for a block of SQL."""
    sql = strip_comments(text)
    tables, schemas = {}, {}
    params = list(params or [])
    for statement in split_top_level(sql, ";"):
        try:
            _analyze_statement(statement, source, resource, allow_data, scope,
                               params, tables, schemas)
        except (re.error, ValueError, IndexError):
            continue
    primary = ""
    for ref in tables.values():
        if any(s in ref.statements for s in ("INSERT", "UPDATE", "SELECT",
                                             "DELETE")):
            primary = ref.name
            break
    if not primary and tables:
        primary = next(iter(tables))
    return tables, schemas, primary


def parse_sql_text(text, source="", resource="", allow_data=True, scope="",
                   params=None):
    """Return (tables, schemas) found in a block of SQL text."""
    tables, schemas, _primary = parse_sql_text_detail(
        text, source, resource, allow_data, scope, params)
    return tables, schemas


# --------------------------------------------------------------------------
# Type inference
# --------------------------------------------------------------------------
def infer_type(column, col=None):
    """SQL type for a column, from name plus gathered evidence."""
    c = column.lower()

    if col is not None and (col.json or col.kind == "json"):
        return "LONGTEXT"
    if c == "id":
        return "INT NOT NULL AUTO_INCREMENT"
    if c in STRING_WORDS or c.endswith(("citizenid", "license", "steamid")):
        return "VARCHAR(64) NOT NULL" if c in ("citizenid", "license",
                                              "identifier") else "VARCHAR(64)"
    if c in ("plate", "plate_number", "numberplate"):
        return "VARCHAR(16) NOT NULL"
    if c in ("hash", "model", "vehicle", "vehicle_model"):
        return "VARCHAR(64)"
    if c in ("name", "label", "adress", "address", "title", "type", "category"):
        return "VARCHAR(128)"
    if c in ("created_at", "created", "date_created"):
        return "DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP"
    if c in ("updated_at", "updated", "last_seen", "last_updated"):
        return ("DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP "
                "ON UPDATE CURRENT_TIMESTAMP")
    if c == "time":
        return "TIME"
    if c.endswith("_at") or c in ("birthdate", "birthday"):
        return "DATE" if c in ("birthdate", "birthday") else "DATETIME"
    if c.startswith(("is_", "has_", "can_")) or c in BOOL_WORDS:
        return "TINYINT(1) NOT NULL DEFAULT 0"
    if c in MONEY_WORDS or c.endswith(("_price", "_money", "_cost", "_amount")):
        return "BIGINT NOT NULL DEFAULT 0"
    if c in INT_WORDS or c.endswith(("_count", "_level", "_id")):
        return "INT NOT NULL DEFAULT 0"

    kind = col.kind if col is not None else ""
    if kind == "hash":
        return "VARCHAR(64)"
    if kind == "datetime":
        return "DATETIME"
    if kind == "bool":
        return "TINYINT(1) NOT NULL DEFAULT 0"
    if kind == "float":
        return "DOUBLE"
    if kind == "int":
        return "INT"
    if kind == "string":
        return "VARCHAR(255)"

    if any(word in c for word in MONEY_WORDS):
        return "BIGINT NOT NULL DEFAULT 0"
    if any(word in c for word in INT_WORDS) or c.endswith("_id"):
        return "INT"
    if any(word in c for word in JSON_WORDS):
        return "LONGTEXT"
    if any(word in c for word in (
            "data", "metadata", "json", "description", "reason", "message",
            "text", "note", "content")):
        return "LONGTEXT"
    return "VARCHAR(255)"


def _safe_comment(text, limit=400):
    text = (text or "").replace("\r", " ").replace("\n", " ")
    text = re.sub(r"[\x00-\x1f]", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:limit]


def _col_sort(name):
    return (0 if name.lower() == "id" else 1, name.lower())


def _plan_keys(table, ref):
    """(primary key columns, extra index columns, added_id)."""
    cols = set(ref.columns)
    if "id" in cols:
        return ["id"], sorted(ref.keys - {"id"})[:6], False
    if "plate" in cols:
        return ["plate"], sorted(ref.keys - {"plate"})[:6], False
    if "name" in cols:
        return ["name"], sorted(ref.keys - {"name"})[:6], False
    if "citizenid" in cols:
        return ["citizenid"], sorted(ref.keys - {"citizenid"})[:6], False
    return ["id"], sorted(ref.keys)[:6], True


def create_table_sql(table, ref):
    """Complete CREATE TABLE built from the evidence in ref."""
    plan_cols = dict(ref.columns)
    pks, indexes, added_id = _plan_keys(table, ref)
    if added_id:
        plan_cols = {"id": model.ColumnRef("id"), **plan_cols}
    body = []
    names = sorted(plan_cols, key=_col_sort)
    for name in names:
        col = plan_cols[name]
        if name == "id" and name in pks:
            sql_type = "INT NOT NULL AUTO_INCREMENT"
        elif name in pks:
            sql_type = infer_type(name, col).replace(" NOT NULL", "") + \
                " NOT NULL"
        else:
            sql_type = infer_type(name, col)
        if "NOT NULL" not in sql_type.upper() and "LONGTEXT" not in sql_type:
            sql_type += " DEFAULT NULL"
        elif "LONGTEXT" in sql_type:
            sql_type += " DEFAULT NULL"
        suffix = " /* JSON */" if col.json else ""
        body.append("  `%s` %s%s" % (name, sql_type, suffix))
    clauses = ["  PRIMARY KEY (`%s`)" % "`, `".join(pks)]
    for name in indexes:
        if name in plan_cols:
            clauses.append("  KEY `idx_%s` (`%s`)" % (name, name))
    for name in sorted(ref.unique - set(pks))[:4]:
        if name in plan_cols:
            clauses.append("  UNIQUE KEY `uq_%s` (`%s`)" % (name, name))
    statement = ["CREATE TABLE IF NOT EXISTS `%s` (" % table,
                 ",\n".join(body + clauses),
                 ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 "
                 "COLLATE=utf8mb4_unicode_ci;"]
    return "\n".join(statement)


def _evidence_line(ref):
    bits = []
    if ref.inserts:
        bits.append("%d insert" % ref.inserts)
    if ref.reads:
        bits.append("%d select" % ref.reads)
    if ref.deleted:
        bits.append("%d delete" % ref.deleted)
    keys = sorted(ref.keys)
    if keys:
        bits.append("filters: " + ", ".join(keys[:6]))
    return ", ".join(bits) or "referenced in SQL"


def build_scaffold(result, generated=None):
    generated = generated or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    c = result.counts
    framework = _safe_comment(result.framework)
    active = result.active_frameworks
    lines = [
        "-- " + "=" * 75,
        "--  fxapK - generated FiveM SQL",
        "--  generated  " + generated,
        "--  source     " + _safe_comment(result.root),
        "--  framework  %s / %s" % (framework, _safe_comment(result.driver)),
        "--  REVIEW EVERY STATEMENT BEFORE RUNNING.",
        "--",
        "--  CREATE statements below are assembled from what the scripts",
        "--  actually do: INSERT/UPDATE/SELECT columns, WHERE filters, row",
        "--  field reads, JSON markers and literal value types. Types are",
        "--  inferred, so review every line before importing.",
        "--",
        "--  fxapK never connects to MySQL, never runs SQL, never edits the",
        "--  scanned resources. Nothing here is applied automatically.",
        "--  fxapK is static analysis: review every inferred type.",
        "--",
        "--  active framework : %s" % (", ".join(sorted(active)) or "unknown"),
        "--  active gaps      : %d" % c["gaps"],
        "--  inactive-framework tables : %d" % c["inactive_gaps"],
        "--  column gaps      : %d" % c["gap_columns"],
        "-- " + "=" * 75,
        "",
        "SET NAMES utf8mb4;",
        "SET FOREIGN_KEY_CHECKS = 0;",
        "",
    ]

    if not result.gaps and not result.inactive_gaps and not result.column_gaps:
        lines += ["-- No missing tables or columns found.", ""]
        return "\n".join(lines) + "\n"

    def emit(mapping, header, note):
        nonlocal lines
        if not mapping:
            return
        lines.extend([
            "-- " + "=" * 75,
            "-- " + header,
        ])
        for line in note:
            lines.append("-- " + line)
        lines.extend(["-- " + "=" * 75, ""])
        for table in sorted(mapping, key=str.lower):
            ref = mapping[table]
            scope = model.scope_summary(ref.scopes)
            lines += [
                "-- " + "-" * 75,
                "-- %s  [%s]  scope: %s" % (table, ref.confidence, scope),
                "-- referenced by: " + _safe_comment(
                    ", ".join(sorted(ref.resources)), 500),
                "-- evidence: " + _safe_comment(_evidence_line(ref), 500),
            ]
            if ref.statements:
                lines.append("-- statements: " +
                             ", ".join(sorted(ref.statements)))
            lines.append("-- " + "-" * 75)
            if ref.dynamic and not ref.columns:
                lines.append("-- DYNAMIC TABLE NAME: assembled at runtime.")
                lines.append("-- No CREATE is emitted; confirm the real name.")
                lines.append("")
                continue
            if not ref.columns:
                lines.append("-- NO COLUMN EVIDENCE: the table is named but no")
                lines.append("-- readable column use was found (possible "
                             "wrapper or escrow).")
                lines.append("-- CREATE TABLE IF NOT EXISTS `%s` (" % table)
                lines.append("--   `id` INT NOT NULL AUTO_INCREMENT,")
                lines.append("--   PRIMARY KEY (`id`)")
                lines.append("-- ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;")
                lines.append("")
                continue
            created = create_table_sql(table, ref)
            for line in created.splitlines():
                if line.startswith("  --"):
                    lines.append("--" + line)
                else:
                    lines.append(line)
            lines.append("")

    emit(result.gaps, "ACTIVE GAPS - missing tables on the scanned framework",
         ["These statements are ready to review and import. Primary keys and",
          "indexes come from the key columns the scripts filter on."])

    emit(result.inactive_gaps,
         "INACTIVE FRAMEWORK REFERENCES - not used by the scanned framework",
         ["The scanned server runs %s. The code below only executes on a"
          % (", ".join(sorted(active)) or "an unknown framework"),
          "different framework (or the opposite branch of a framework check).",
          "The CREATE is complete so the branch still has a schema, but the",
          "table is not an active break on this server."])

    if not result.gaps and not result.inactive_gaps:
        lines += ["-- No missing tables found.", ""]

    if result.column_gaps:
        merged = {}
        for gap in result.column_gaps:
            key = (gap.table, gap.column)
            if key not in merged:
                merged[key] = gap
            else:
                if gap.resource not in merged[key].resource:
                    merged[key].resource += ", " + gap.resource
        lines += [
            "-- " + "=" * 75,
            "-- COLUMN GAPS - review, then uncomment only if the table lacks",
            "-- these columns. Existing schemas are not modified by fxapK.",
            "-- " + "=" * 75,
            "",
        ]
        for (table, column) in sorted(merged, key=lambda k: (k[0].lower(),
                                                             k[1].lower())):
            gap = merged[(table, column)]
            lines += [
                "-- %s.%s" % (table, column),
                "-- referenced by: " + _safe_comment(gap.resource, 500),
                "-- existing columns: " + _safe_comment(
                    ", ".join(gap.existing) or "(none parsed)", 500),
                "-- ALTER TABLE `%s` ADD COLUMN `%s` %s;"
                % (table, column, infer_type(column)),
                "",
            ]

    lines += ["SET FOREIGN_KEY_CHECKS = 1;", "",
              "-- end of fxapK scaffold", ""]
    return "\n".join(lines) + "\n"


def _md_escape(text):
    return str(text or "").replace("|", "\\|").replace("\n", " ")


def resource_status(result, r):
    if r.escrowed:
        return "ESCROW"
    if any(t in result.gaps for t in r.tables):
        return "GAP"
    if any(g.resource == r.rel or r.rel in g.resource.split(", ")
           for g in result.column_gaps):
        return "COL GAP"
    if any(t in result.inactive_gaps for t in r.tables):
        return "FW-SCOPED"
    if r.has_db and not r.has_sql:
        return "NO SQL"
    if r.has_db:
        return "OK"
    return "NO DB"


def build_markdown(result, generated=None):
    generated = generated or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    c = result.counts
    out = [
        "# fxapK report",
        "",
        "- generated: `%s`" % generated,
        "- root: `%s`" % _md_escape(result.root),
        "- framework: **%s**" % _md_escape(result.framework),
        "- driver: **%s**" % _md_escape(result.driver),
        "- elapsed: %.2f s" % result.elapsed,
        "- cancelled: %s" % ("yes" if result.cancelled else "no"),
        "",
        "## Stats",
        "",
        "| metric | value |",
        "| --- | ---: |",
        "| resources | %d |" % c["resources"],
        "| resources with SQL | %d |" % c["with_sql"],
        "| resources missing SQL | %d |" % c["missing_sql"],
        "| active gap tables | %d |" % c["gaps"],
        "| generated CREATE statements | %d |" % c["generated"],
        "| inactive-framework tables | %d |" % c["inactive_gaps"],
        "| resources with gaps | %d |" % c["gap_resources"],
        "| column gaps | %d |" % c["gap_columns"],
        "| framework core tables used | %d |" % c["core_used"],
        "| escrowed resources | %d |" % c["escrowed"],
        "| dynamic references | %d |" % c["dynamic"],
        "| files scanned | %d |" % result.files_scanned,
        "| bytes scanned | %d |" % result.bytes_scanned,
        "",
        "## Gap tables",
        "",
    ]
    if result.gaps:
        out += ["| table | confidence | columns | filters | referenced by |",
                "| --- | --- | ---: | --- | --- |"]
        for table in sorted(result.gaps, key=str.lower):
            ref = result.gaps[table]
            out.append("| `%s` | %s | %d | %s | %s |" % (
                _md_escape(table), ref.confidence, len(ref.columns),
                _md_escape(", ".join(sorted(ref.keys)) or "-"),
                _md_escape(", ".join(sorted(ref.resources)))))
    else:
        out.append("No active missing tables found.")
    out += ["", "## Inactive-framework tables", ""]
    if result.inactive_gaps:
        out += ["| table | scope | confidence | columns | referenced by |",
                "| --- | --- | --- | ---: | --- |"]
        for table in sorted(result.inactive_gaps, key=str.lower):
            ref = result.inactive_gaps[table]
            scopes = model.scope_summary(ref.scopes)
            out.append("| `%s` | %s | %s | %d | %s |" % (
                _md_escape(table), _md_escape(scopes), ref.confidence,
                len(ref.columns),
                _md_escape(", ".join(sorted(ref.resources)))))
    else:
        out.append("No framework-scoped tables found.")
    out += ["", "## Column gaps", ""]
    if result.column_gaps:
        out += ["| table | column | referenced by | existing columns |",
                "| --- | --- | --- | --- |"]
        for gap in result.column_gaps:
            out.append("| `%s` | `%s` | %s | %s |" % (
                _md_escape(gap.table), _md_escape(gap.column),
                _md_escape(gap.resource),
                _md_escape(", ".join(gap.existing) or "(none parsed)")))
    else:
        out.append("No column gaps found.")
    out += ["", "## Resources", "",
            "| resource | db | sql | tables | status |",
            "| --- | --- | --- | ---: | --- |"]
    for r in sorted(result.resources, key=lambda x: x.rel.lower()):
        sql_files = "yes" if r.sql_files else ("docs" if r.doc_sql else "no")
        out.append("| `%s` | %s | %s | %d | %s |" % (
            _md_escape(r.rel), "yes" if r.has_db else "no", sql_files,
            len(r.tables), resource_status(result, r)))
    if result.escrowed:
        out += ["", "## Escrowed resources", "",
                "These resources contain FXAP/binary scripts. fxapK does not "
                "inspect or bypass them.", ""]
        for r in sorted(result.escrowed, key=lambda x: x.rel.lower()):
            out.append("- `%s` - %s" % (
                _md_escape(r.rel),
                _md_escape(", ".join(r.escrow_files) or "binary script")))
    if result.dynamic:
        out += ["", "## Dynamic references", "",
                "Table names assembled at runtime cannot be resolved "
                "statically. These are reported, not scaffolded.", ""]
        for d in result.dynamic:
            out.append("- `%s` - `%s` - `%s`" % (
                _md_escape(d.resource), _md_escape(d.file),
                _md_escape(d.snippet)))
    errors = list(result.errors)
    for r in result.resources:
        errors.extend("%s: %s" % (r.rel, e) for e in r.errors)
    if errors:
        out += ["", "## Errors", ""]
        for e in errors[:100]:
            out.append("- %s" % _md_escape(e))
        if len(errors) > 100:
            out.append("- ... %d more" % (len(errors) - 100))
    out += [
        "",
        "---",
        "",
        "fxapK never connects to MySQL, never runs SQL and never edits the "
        "scanned resources. Treat every scaffold as a draft.",
        "",
    ]
    return "\n".join(out)


def _json_ref(name, ref):
    return {
        "table": name,
        "confidence": ref.confidence,
        "dynamic": ref.dynamic,
        "scopes": {label: sorted(owners)
                   for label, owners in sorted(ref.scopes.items())},
        "columns": sorted(ref.columns),
        "keys": sorted(ref.keys),
        "resources": sorted(ref.resources),
        "statements": sorted(ref.statements),
        "evidence": {
            column: {
                "kind": col.kind,
                "json": col.json,
                "indexed": col.indexed,
                "sources": sorted(col.sources),
            }
            for column, col in sorted(ref.columns.items())
        },
        "sql": create_table_sql(name, ref) if ref.columns else "",
    }


def build_json(result, generated=None):
    generated = generated or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return {
        "tool": "fxapK",
        "version": model.TOOL_VERSION,
        "generated": generated,
        "root": result.root,
        "framework": result.framework,
        "frameworks": list(result.frameworks),
        "driver": result.driver,
        "elapsed": round(result.elapsed, 3),
        "cancelled": result.cancelled,
        "stats": result.counts,
        "gaps": [_json_ref(name, ref) for name, ref in
                 sorted(result.gaps.items(), key=lambda kv: kv[0].lower())],
        "inactive_gaps": [_json_ref(name, ref) for name, ref in
                          sorted(result.inactive_gaps.items(),
                                 key=lambda kv: kv[0].lower())],
        "column_gaps": [
            {
                "table": g.table,
                "column": g.column,
                "resource": g.resource,
                "existing": list(g.existing),
            }
            for g in result.column_gaps
        ],
        "core_tables": sorted(result.core_tables),
        "core_used": sorted(result.core_used),
        "escrowed": [
            {"resource": r.rel, "files": list(r.escrow_files)}
            for r in sorted(result.escrowed, key=lambda x: x.rel.lower())
        ],
        "dynamic": [
            {"resource": d.resource, "file": d.file, "snippet": d.snippet}
            for d in result.dynamic
        ],
        "resources": [
            {
                "resource": r.rel,
                "path": r.path,
                "manifest": r.manifest,
                "framework": r.framework,
                "driver": r.driver,
                "escrowed": r.escrowed,
                "sql_files": list(r.sql_files),
                "doc_sql": list(r.doc_sql),
                "tables": {
                    name: {
                        "confidence": ref.confidence,
                        "dynamic": ref.dynamic,
                        "scopes": sorted(ref.scopes),
                        "columns": sorted(ref.columns),
                        "statements": sorted(ref.statements),
                    }
                    for name, ref in sorted(r.tables.items())
                },
                "errors": list(r.errors),
            }
            for r in sorted(result.resources, key=lambda x: x.rel.lower())
        ],
        "errors": list(result.errors),
    }


def dump_json(result, generated=None):
    return json.dumps(build_json(result, generated), indent=2, ensure_ascii=False)
