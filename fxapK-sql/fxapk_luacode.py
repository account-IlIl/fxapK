"""fxapK - Lua/JS code-flow mining.

The SQL text tells us which tables and columns a script touches. This module
reads the code around each SQL literal for the rest of the evidence:

* enclosing framework branches (``if Config.Framework == "ESX" ... else``)
* early-return framework guards (``if GetResourceState('qb-core') ~= 'started'
  then return end``)
* result-row field access (``for _, v in pairs(rows) do v.name``)
* parameter types from the argument table after the query
* JSON markers (``json.decode(row.mods)``)

Everything is static text analysis. No Lua is executed.
"""
import re

FRAMEWORKS = {"ESX", "QBCore", "QBox", "Ox", "vRP"}
FRAMEWORK_TOKENS = {
    "esx": "ESX",
    "es_extended": "ESX",
    "qb-core": "QBCore",
    "qbcore": "QBCore",
    "qb": "QBCore",
    "qbx_core": "QBox",
    "qbx": "QBox",
    "qbox": "QBox",
    "ox_core": "Ox",
    "ox": "Ox",
    "vrp": "vRP",
}

RE_TOKEN = re.compile(r"\b(function|if|for|while|elseif|else|then|end)\b")
RE_GUARD_BODY = re.compile(r"^\s*return\b[^\n]*$", re.I)
RE_FW_A = re.compile(
    r"(?:Framework\s*\.\s*(?:CurrentFramework|GetFrameworkName\s*\(\s*\))"
    r"|Config\s*\.\s*Framework)"
    r"\s*(==|~=|!=)\s*['\"]([^'\"]+)['\"]", re.I)
RE_FW_B = re.compile(
    r"['\"]([^'\"]+)['\"]\s*(==|~=|!=)\s*"
    r"(?:Framework\s*\.\s*(?:CurrentFramework|GetFrameworkName\s*\(\s*\))"
    r"|Config\s*\.\s*Framework)", re.I)
RE_STATE = re.compile(
    r"GetResourceState\s*\(\s*['\"]([^'\"]+)['\"]\s*\)"
    r"\s*(==|~=|!=)\s*['\"]([^'\"]+)['\"]", re.I)
RE_FUNC = re.compile(r"\bfunction\s+([A-Za-z_][\w.:]*)\s*\(([^)]*)\)", re.I)
RE_PARAM_LOOP = re.compile(
    r"\bfor\s+[^;]*?\bin\s+(?:pairs|ipairs)\s*\(\s*([A-Za-z_]\w*)\s*\)", re.I)


def framework_name(token):
    if not token:
        return ""
    low = token.strip().lower()
    if low.startswith("esx_") or low.startswith("es_extended"):
        return "ESX"
    return FRAMEWORK_TOKENS.get(low, "")


def mask_code(text, js=False):
    """Blank comments and string bodies, preserving length and newlines."""
    out = list(text)
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == "-" and not js and i + 1 < n and text[i + 1] == "-":
            m = re.match(r"--\[(=*)\[", text[i:])
            if m:
                close = "]" + m.group(1) + "]"
                j = text.find(close, i + m.end())
                end = n if j < 0 else j + len(close)
            else:
                j = text.find("\n", i)
                end = n if j < 0 else j
            for k in range(i, end):
                if out[k] != "\n":
                    out[k] = " "
            i = end
            continue
        if c == "/" and js and i + 1 < n and text[i + 1] == "/":
            j = text.find("\n", i)
            end = n if j < 0 else j
            for k in range(i, end):
                out[k] = " "
            i = end
            continue
        if c == "/" and js and i + 1 < n and text[i + 1] == "*":
            j = text.find("*/", i + 2)
            end = n if j < 0 else j + 2
            for k in range(i, end):
                if out[k] != "\n":
                    out[k] = " "
            i = end
            continue
        if c in "'\"`":
            quote = c
            j = i + 1
            while j < n:
                ch = text[j]
                if ch == "\\" and j + 1 < n:
                    j += 2
                    continue
                if ch == quote:
                    j += 1
                    break
                j += 1
            for k in range(i + 1, max(i + 1, j - 1)):
                if out[k] != "\n":
                    out[k] = " "
            i = max(j, i + 1)
            continue
        i += 1
    return "".join(out)


def scan_blocks(masked, pos, source=None):
    """Return (enclosing ifs, early guards, current function id).

    ``enclosing`` is a list of ``(cond, branch)`` where branch is "then" or
    "else". ``guards`` is a list of conditions from ``if ... then return end``
    blocks that have already closed before ``pos`` in the same function.
    Conditions are sliced from ``source`` so quoted framework names survive
    the string masking.
    """
    source = source if source is not None else masked
    stack = []
    guards = []
    fid = 0
    current_fid = 0
    limit = min(pos, len(masked))
    for match in RE_TOKEN.finditer(masked, 0, limit):
        token = match.group(1)
        if token == "function":
            fid += 1
            stack.append({"kind": "function", "fid": fid})
            current_fid = fid
            continue
        if token == "if":
            stack.append({"kind": "if", "cond_start": match.end(), "cond": None,
                          "branch": "then", "fid": current_fid,
                          "body_start": match.end()})
            continue
        if token == "elseif":
            frame = _top(stack, "if")
            if frame is not None:
                frame["cond_start"] = match.end()
                frame["cond"] = None
                frame["branch"] = "then"
            continue
        if token == "then":
            frame = _top(stack, "if")
            if frame is not None and frame["cond"] is None:
                frame["cond"] = source[frame["cond_start"]:match.start()]
                frame["body_start"] = match.end()
            continue
        if token == "else":
            frame = _top(stack, "if")
            if frame is not None:
                frame["branch"] = "else"
                frame["body_start"] = match.end()
            continue
        if token in ("for", "while"):
            stack.append({"kind": "loop", "fid": current_fid})
            continue
        if token == "end" and stack:
            frame = stack.pop()
            if frame["kind"] == "function":
                current_fid = 0
                for item in reversed(stack):
                    if item["kind"] == "function":
                        current_fid = item["fid"]
                        break
            elif frame["kind"] == "if" and frame["cond"] is not None:
                body = masked[frame["body_start"]:match.start()]
                if RE_GUARD_BODY.match(body.strip()):
                    guards.append({"cond": frame["cond"], "fid": frame["fid"]})
    enclosing = []
    for frame in stack:
        if frame["kind"] == "if" and frame.get("cond") is not None:
            enclosing.append((frame["cond"], frame["branch"]))
    return enclosing, guards, current_fid


def _top(stack, kind):
    for frame in reversed(stack):
        if frame["kind"] == kind:
            return frame
    return None


def _facts(cond):
    """Framework truth values when `cond` evaluates true."""
    facts = {}
    for match in RE_FW_A.finditer(cond or ""):
        op, token = match.group(1), match.group(2)
        name = framework_name(token)
        if name:
            facts[name] = (op == "==")
    for match in RE_FW_B.finditer(cond or ""):
        token, op = match.group(1), match.group(2)
        name = framework_name(token)
        if name:
            facts[name] = (op == "==")
    for match in RE_STATE.finditer(cond or ""):
        token, op, value = match.group(1), match.group(2), match.group(3)
        name = framework_name(token)
        if name and value.lower() == "started":
            facts[name] = (op == "==")
    return facts


def path_scope(rel_file):
    """Framework implied by the folder the file lives in."""
    parts = (rel_file or "").lower().replace("\\", "/").split("/")[:-1]
    requires = set()
    for index, part in enumerate(parts):
        if part in ("qb-core", "qbcore"):
            requires.add("QBCore")
        elif part == "qb" and index and "framework" in parts[index - 1]:
            requires.add("QBCore")
        elif part in ("qbx_core", "qbx"):
            requires.add("QBox")
        elif part in ("es_extended", "esx"):
            requires.add("ESX")
        elif part == "ox_core":
            requires.add("Ox")
        elif part == "vrp":
            requires.add("vRP")
    return requires


def merge_scope(requires, excludes):
    requires = {r for r in requires if r in FRAMEWORKS}
    excludes = {e for e in excludes if e in FRAMEWORKS}
    requires -= excludes
    parts = sorted(requires) + sorted("not-" + e for e in excludes)
    return "+".join(parts)


def scope_for(text, masked, pos, rel_file=""):
    """Scope label for the code at ``pos`` (see model.scope_is_active)."""
    requires = set(path_scope(rel_file))
    excludes = set()
    enclosing, guards, fid = scan_blocks(masked, pos, text)

    for cond, branch in enclosing:
        for name, truth in _facts(cond).items():
            if branch == "else":
                truth = not truth
            (requires if truth else excludes).add(name)

    for guard in guards:
        # A guard only holds inside the function it lives in. Top-level
        # guards (fid 0) hold for the whole chunk.
        if guard["fid"] not in (0, fid):
            continue
        for name, truth in _facts(guard["cond"]).items():
            # The guarded code runs when the condition is false.
            (excludes if truth else requires).add(name)

    return merge_scope(requires, excludes)


# --------------------------------------------------------------------------
# Result variable and field access
# --------------------------------------------------------------------------
def result_var(text, lit_start):
    before = text[max(0, lit_start - 400):lit_start]
    matches = list(re.finditer(r"([A-Za-z_]\w*)\s*=\s*[^=;{}]*$", before, re.S))
    if not matches:
        return ""
    name = matches[-1].group(1)
    if name.lower() in ("if", "elseif", "while", "return", "local"):
        return ""
    return name


def _loop_body(masked, loop_match):
    """Text of a Lua loop body starting at its `do`."""
    do_match = re.compile(r"\bdo\b", re.I).search(masked, loop_match.end())
    if not do_match:
        return ""
    depth = 1
    for match in RE_TOKEN.finditer(masked, do_match.end()):
        token = match.group(1)
        if token in ("function", "if", "for", "while"):
            depth += 1
        elif token == "end":
            depth -= 1
            if depth == 0:
                return masked[do_match.end():match.start()]
    return masked[do_match.end():]


def _field_hits(body, var):
    names = set()
    for match in re.finditer(
            r"(?<![\w.])%s\s*\.\s*([A-Za-z_]\w*)" % re.escape(var), body):
        names.add(match.group(1))
    for match in re.finditer(
            r"(?<![\w.])%s\s*\[\s*['\"]([^'\"]+)['\"]\s*\]" % re.escape(var),
            body):
        names.add(match.group(1))
    return {n for n in names if not n.startswith("_")}


def _flags_for(body, var, column):
    """Type/JSON hints attached to one field access."""
    pat = (r"(?<![\w.])%s\s*(?:\.\s*%s|\[\s*['\"]%s['\"]\s*\])"
           % (re.escape(var), re.escape(column), re.escape(column)))
    flags = set()
    if re.search(r"json\s*\.\s*decode\s*\(\s*" + pat, body, re.I):
        flags.add("json")
    if re.search(r"tonumber\s*\(\s*" + pat, body, re.I):
        flags.add("int")
    if re.search(pat + r"\s*==\s*(?:true|false)\b", body, re.I):
        flags.add("bool")
    return flags


def _stop_position(masked, var, start, limit):
    """End of the variable's live window: next assignment or function."""
    segment = masked[start:limit]
    stop = len(segment)
    assign = re.search(r"(?<![\w.])%s\s*=(?!=)" % re.escape(var), segment)
    if assign:
        stop = assign.start()
    definition = re.search(r"\n\s*(?:local\s+)?function\b", segment)
    if definition and definition.start() < stop:
        stop = definition.start()
    return start + stop


def harvest_result(text, masked, lit_start, lit_end, result=None):
    """Fields read from the query result variable after a SQL literal.

    Returns ``{column: set(flags)}``. Flags: json/int/bool.
    """
    var = result or result_var(text, lit_start)
    if not var:
        return {}
    out = {}

    def add(column, flags=()):
        if not column:
            return
        out.setdefault(column, set()).update(flags)

    window_end = _stop_position(masked, var, lit_end,
                                min(len(masked), lit_end + 12000))
    code_segment = masked[lit_end:window_end]

    loop_re = re.compile(
        r"\bfor\s+([^;]*?)\bin\s+(?:pairs|ipairs)\s*\(\s*%s\s*\)"
        % re.escape(var), re.I)
    found_loop = False
    for match in loop_re.finditer(masked, lit_end, window_end):
        found_loop = True
        variables = [v.strip() for v in match.group(1).split(",") if v.strip()]
        value_var = variables[-1] if variables else ""
        if not re.fullmatch(r"[A-Za-z_]\w*", value_var or ""):
            continue
        body = _loop_body(masked, match)
        for column in _field_hits(body, value_var):
            add(column, _flags_for(body, value_var, column))

    if not found_loop:
        direct = re.compile(
            r"(?<![\w.])%s\s*\.\s*([A-Za-z_]\w*)" % re.escape(var))
        indexed = re.compile(
            r"(?<![\w.])%s\s*\[\s*\d+\s*\]\s*\.\s*([A-Za-z_]\w*)"
            % re.escape(var))
        for match in indexed.finditer(code_segment):
            add(match.group(1), _flags_for(code_segment, var, match.group(1)))
        for match in direct.finditer(code_segment):
            add(match.group(1), _flags_for(code_segment, var, match.group(1)))

    # json.decode(row.field) and json.decode(row[1].field) are the
    # strongest JSON markers we can see.
    for match in re.finditer(
            r"json\s*\.\s*decode\s*\(\s*(?<![\w.])%s\s*(?:\[\s*\d+\s*\])?\s*"
            r"\.\s*([A-Za-z_]\w*)" % re.escape(var), code_segment, re.I):
        add(match.group(1), {"json"})
    return out


# --------------------------------------------------------------------------
# Query parameters
# --------------------------------------------------------------------------
def _balanced(text, open_idx, pairs):
    opener = text[open_idx]
    closer = pairs[opener]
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
        elif c in "'\"":
            quote = c
        elif c == opener:
            depth += 1
        elif c == closer:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def split_args(text):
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
        if c in "'\"":
            quote = c
            buf.append(c)
            i += 1
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth = max(0, depth - 1)
        if c == "," and depth == 0:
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


def value_kind(expr):
    expr = (expr or "").strip()
    if not expr:
        return ""
    low = expr.lower()
    if re.match(r"^json\s*\.\s*encode\s*\(", low) or \
            low.startswith("json_encode") or low.startswith("json.stringify"):
        return "json"
    if re.match(r"^(?:get_hash_key|gethashkey|joaat)\s*\(", low):
        return "hash"
    if re.match(r"^os\s*\.\s*time\s*\(", low) or \
            re.match(r"^now\s*\(\s*\)", low):
        return "datetime"
    if low in ("true", "false"):
        return "bool"
    if low == "nil":
        return ""
    if re.match(r"^[-+]?\d+$", low):
        return "int"
    if re.match(r"^[-+]?\d*\.\d+$", low):
        return "float"
    if re.match(r"^[-+]?\d+\.\d*(?:e[-+]?\d+)?$", low):
        return "float"
    if re.match(r"^['\"]", expr):
        return "string"
    if re.match(r"^[-+]?\d+[eE][-+]?\d+$", low):
        return "float"
    if low.startswith(("null", "undefined", "false")):
        return "bool" if low.startswith("false") else ""
    return ""


def parse_params(text, lit_end):
    """Types of the argument table passed after a query literal."""
    rest = text[lit_end:lit_end + 6000]
    match = re.match(r"\s*,\s*", rest)
    if not match:
        return []
    cursor = lit_end + match.end()
    if cursor >= len(text):
        return []
    opener = text[cursor]
    if opener not in "{[":
        return []
    close = _balanced(text, cursor, {"{": "}", "[": "]"})
    if close < 0:
        return []
    body = text[cursor + 1:close]
    kinds = []
    for arg in split_args(body):
        arg = re.sub(r"^\s*[A-Za-z_]\w*\s*=\s*", "", arg)   # key = value
        kinds.append(value_kind(arg))
    return kinds


# --------------------------------------------------------------------------
# Shared database helpers
# --------------------------------------------------------------------------
def helper_fields(text, masked):
    """Fields read from a function's first parameter when it loops over it.

    Catches layers like ``FormatPlayersQuery(data)`` that turn raw SQL rows
    into a table without naming the query variable at the call site.
    """
    helpers = {}
    for match in RE_FUNC.finditer(masked):
        params = [p.strip() for p in match.group(2).split(",") if p.strip()]
        params = [p for p in params if re.fullmatch(r"[A-Za-z_]\w*", p)]
        if not params:
            continue
        param = params[0]
        body_start = masked.find("\n", match.end())
        if body_start < 0:
            body_start = match.end()
        depth = 1
        end = len(masked)
        for token in RE_TOKEN.finditer(masked, body_start):
            if token.group(1) == "function":
                depth += 1
            elif token.group(1) == "end":
                depth -= 1
                if depth == 0:
                    end = token.start()
                    break
        body = masked[body_start:end]
        for loop in RE_PARAM_LOOP.finditer(body):
            if loop.group(1) != param:
                continue
            variables = [v.strip() for v in
                         body[loop.start():loop.end()].split(" in ")[0]
                         .replace("for", "").split(",") if v.strip()]
            value_var = variables[-1] if variables else ""
            if not re.fullmatch(r"[A-Za-z_]\w*", value_var or ""):
                continue
            loop_body = _loop_body(body, loop)
            for column in _field_hits(loop_body, value_var):
                helpers.setdefault(match.group(1), {}).setdefault(
                    column, set()).update(
                        _flags_for(loop_body, value_var, column))
    return helpers


def apply_helpers(text, lit_end, helpers, fields):
    """Add fields from a helper function called with the query result."""
    for name, columns in helpers.items():
        short = name.split(":")[-1].split(".")[-1]
        if not re.search(r"\b%s\s*\(" % re.escape(short), text[lit_end:lit_end + 6000]):
            continue
        for column, flags in columns.items():
            fields.setdefault(column, set()).update(flags)
    return fields
