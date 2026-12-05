"""fxapK - shared data model.

Everything the scanner finds is normalised into these objects so the SQL
builder and the terminal UI never have to touch raw file text.
"""
from dataclasses import dataclass, field

CONF_RANK = {"NONE": 0, "LOW": 1, "MED": 2, "HIGH": 3}

TOOL_NAME = "fxapK"
TOOL_VERSION = "1.1.0"

# Evidence kinds, strongest first. The SQL builder turns votes into a type.
KIND_RANK = {
    "json": 6,
    "hash": 5,
    "datetime": 4,
    "float": 3,
    "int": 2,
    "bool": 1,
    "string": 0,
}


def max_conf(a, b):
    return a if CONF_RANK.get(a, 0) >= CONF_RANK.get(b, 0) else b


def scope_is_active(label, active_frameworks):
    """True when a scope label holds for the server being scanned.

    A label is a '+'-joined list: ``QBCore`` requires that framework,
    ``not-ESX`` excludes it. An empty label means "unconditional".
    """
    if not label:
        return True
    if not active_frameworks:
        return True
    for part in label.split("+"):
        part = part.strip()
        if not part:
            continue
        negated = part.startswith("not-")
        name = part[4:] if negated else part
        if negated:
            if name in active_frameworks:
                return False
        elif name not in active_frameworks:
            return False
    return True


def scope_display(label):
    if not label:
        return "always"
    return label.replace("+", " + ")


def _scope_parts(label):
    requires, excludes = set(), set()
    for part in (label or "").split("+"):
        part = part.strip()
        if not part:
            continue
        if part.startswith("not-"):
            excludes.add(part[4:])
        else:
            requires.add(part)
    return requires, excludes


def _scope_covers(inner, outer):
    """True when every server matching `inner` also matches `outer`."""
    inner_req, inner_exc = _scope_parts(inner)
    outer_req, outer_exc = _scope_parts(outer)
    return outer_req <= inner_req and outer_exc <= inner_exc


def scope_summary(scopes, limit=3):
    labels = sorted(set(scopes or []))
    if not labels:
        return "always"
    if "" in labels:
        scoped = [scope_display(s) for s in labels if s]
        if not scoped:
            return "always"
        return "always (+%d scoped)" % len(scoped)
    # A broad scope makes the narrower branches redundant in a summary:
    # QBCore already covers QBCore+not-QBox.
    kept = []
    for label in labels:
        covered = any(other != label and _scope_covers(label, other)
                      for other in labels)
        if not covered:
            kept.append(scope_display(label))
    if len(kept) <= limit:
        return ", ".join(kept)
    return "%s +%d" % (", ".join(kept[:limit]), len(kept) - limit)


@dataclass
class ColumnRef:
    name: str
    sources: set = field(default_factory=set)
    kinds: dict = field(default_factory=dict)     # kind -> vote count
    json: bool = False
    not_null: bool = False
    indexed: bool = False                        # used in WHERE/JOIN equality
    unique: bool = False
    defaults: set = field(default_factory=set)

    def add_kind(self, kind, weight=1):
        if not kind:
            return
        self.kinds[kind] = self.kinds.get(kind, 0) + weight

    @property
    def kind(self):
        if self.json:
            return "json"
        if not self.kinds:
            return ""
        return max(self.kinds.items(),
                   key=lambda kv: (KIND_RANK.get(kv[0], 0), kv[1]))[0]

    def merge(self, other):
        self.sources |= set(other.sources)
        for kind, count in other.kinds.items():
            self.kinds[kind] = self.kinds.get(kind, 0) + count
        self.json = self.json or other.json
        self.not_null = self.not_null or other.not_null
        self.indexed = self.indexed or other.indexed
        self.unique = self.unique or other.unique
        self.defaults |= set(other.defaults)
        return self


@dataclass
class TableRef:
    name: str
    columns: dict = field(default_factory=dict)
    sources: set = field(default_factory=set)
    resources: set = field(default_factory=set)
    statements: set = field(default_factory=set)
    confidence: str = "LOW"
    dynamic: bool = False
    keys: set = field(default_factory=set)       # equality / join columns
    unique: set = field(default_factory=set)     # UNIQUE KEY candidates
    pks: set = field(default_factory=set)        # hinted primary keys
    scopes: dict = field(default_factory=dict)   # label -> set(resources)
    inserts: int = 0
    reads: int = 0
    deleted: int = 0

    def add_column(self, name, source=""):
        if not name:
            return
        col = self.columns.get(name)
        if col is None:
            col = ColumnRef(name)
            self.columns[name] = col
        if source:
            col.sources.add(source)

    def column(self, name, source=""):
        self.add_column(name, source)
        return self.columns[name]

    def add_scope(self, label, resource=""):
        key = label or ""
        bucket = self.scopes.setdefault(key, set())
        if resource:
            bucket.add(resource)

    def merge(self, other):
        for name, col in other.columns.items():
            self.add_column(name, "")
            self.columns[name].merge(col)
        self.sources |= set(other.sources)
        self.resources |= set(other.resources)
        self.statements |= set(other.statements)
        self.keys |= set(other.keys)
        self.unique |= set(other.unique)
        self.pks |= set(other.pks)
        for label, owners in other.scopes.items():
            bucket = self.scopes.setdefault(label, set())
            bucket |= set(owners)
        self.confidence = max_conf(self.confidence, other.confidence)
        self.dynamic = self.dynamic or other.dynamic
        self.inserts += other.inserts
        self.reads += other.reads
        self.deleted += other.deleted
        return self


@dataclass
class TableSchema:
    name: str
    columns: dict = field(default_factory=dict)       # column -> raw SQL type
    source: str = ""
    resource: str = ""


@dataclass
class Resource:
    rel: str
    path: str
    manifest: str = ""
    framework: str = "Standalone"
    driver: str = "unknown"
    escrowed: bool = False
    escrow_files: list = field(default_factory=list)
    sql_files: list = field(default_factory=list)
    doc_sql: list = field(default_factory=list)
    tables: dict = field(default_factory=dict)        # table -> TableRef
    schema: dict = field(default_factory=dict)        # table -> TableSchema
    files_scanned: int = 0
    bytes_scanned: int = 0
    errors: list = field(default_factory=list)
    dynamic: int = 0
    dynamic_refs: list = field(default_factory=list)
    truncated: bool = False
    framework_hits: dict = field(default_factory=dict)
    driver_hits: dict = field(default_factory=dict)

    @property
    def name(self):
        return self.rel.rsplit("/", 1)[-1]

    @property
    def has_sql(self):
        return bool(self.sql_files or self.doc_sql)

    @property
    def has_db(self):
        return bool(self.tables)

    @property
    def gap_tables(self):
        return [n for n, r in self.tables.items()
                if not r.dynamic and r.confidence != "LOW"]


@dataclass
class ColumnGap:
    table: str
    column: str
    resource: str
    existing: list = field(default_factory=list)


@dataclass
class DynamicRef:
    resource: str
    file: str
    snippet: str


@dataclass
class ScanResult:
    root: str
    resources: list = field(default_factory=list)
    schema: dict = field(default_factory=dict)
    framework: str = "Standalone"
    frameworks: list = field(default_factory=list)
    driver: str = "unknown"
    core_tables: set = field(default_factory=set)
    core_used: set = field(default_factory=set)
    core_framework: dict = field(default_factory=dict)   # table -> framework
    gaps: dict = field(default_factory=dict)
    inactive_gaps: dict = field(default_factory=dict)
    column_gaps: list = field(default_factory=list)
    escrowed: list = field(default_factory=list)
    dynamic: list = field(default_factory=list)
    cancelled: bool = False
    errors: list = field(default_factory=list)
    files_scanned: int = 0
    bytes_scanned: int = 0
    elapsed: float = 0.0
    started: str = ""

    @property
    def active_frameworks(self):
        if not self.frameworks:
            return set()
        if self.framework == "Mixed":
            return set(self.frameworks)
        return {self.framework}

    @property
    def counts(self):
        with_sql = sum(1 for r in self.resources if r.has_sql)
        missing = sum(1 for r in self.resources
                      if r.has_db and not r.has_sql and not r.escrowed)
        gap_res = sum(1 for r in self.resources
                      if any(t in self.gaps for t in r.tables))
        generated = sum(1 for ref in list(self.gaps.values())
                        + list(self.inactive_gaps.values())
                        if ref.columns and not ref.dynamic)
        return {
            "resources": len(self.resources),
            "with_sql": with_sql,
            "missing_sql": missing,
            "gaps": len(self.gaps),
            "gap_resources": gap_res,
            "gap_columns": len(self.column_gaps),
            "inactive_gaps": len(self.inactive_gaps),
            "generated": generated,
            "escrowed": len(self.escrowed),
            "dynamic": len(self.dynamic),
            "errors": len(self.errors),
            "core_used": len(self.core_used),
            "tables": len({t for r in self.resources for t in r.tables}),
        }

    def resource(self, needle):
        needle = (needle or "").lower()
        if not needle:
            return None
        for r in self.resources:
            if needle == r.rel.lower() or needle == r.name.lower():
                return r
        for r in self.resources:
            if needle in r.rel.lower():
                return r
        return None
