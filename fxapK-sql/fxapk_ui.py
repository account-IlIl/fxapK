"""fxapK - terminal shell.

A self-contained tkinter command prompt: dark pane, coloured log, command
history, tab completion and a scan worker that never blocks the UI. No
customtkinter, no theme package, no network. The scanner and SQL builders do
all the real work; this module only talks to them.
"""
import json
import os
import queue
import threading
import traceback
from datetime import datetime
from pathlib import Path

import tkinter as tk
from tkinter import font as tkfont

import fxapk_model as model
import fxapk_scan as scanner
import fxapk_sql as sql

BG = "#0a0c10"
PANEL = "#0f131a"
PANEL_HI = "#131924"
FG = "#d6dde8"
DIM = "#667085"
FAINT = "#39424f"
LINE = "#1b2330"
GREEN = "#59f2a3"
CYAN = "#5ad4f0"
BLUE = "#7fa8ff"
AMBER = "#ffc85c"
RED = "#ff6b81"
MAGENTA = "#c99cf5"
WHITE = "#f2f6fc"

COMMANDS = [
    "help", "scan", "stop", "status", "report", "tables", "resources",
    "resource", "dynamic", "export", "open", "history", "clear", "about",
    "quit",
]

CONF_TAG = {"HIGH": "ok", "MED": "warn", "LOW": "err", "NONE": "err"}

BANNER = [
    "##### #   #  ###  ####  #   #",
    "#     #   # #   # #   # #  # ",
    "####   # #  ##### ####  ###  ",
    "#     #   # #   # #     #  # ",
    "#     #   # #   # #     #   #",
]
BANNER_TAGS = ["b0", "b1", "b2", "b3", "b4"]


def state_dir():
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    root = Path(base) / "fxapK" if base else Path.home() / ".fxapk"
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return root


def clip(text, width):
    text = str(text or "")
    if len(text) <= width:
        return text
    if width <= 1:
        return text[:width]
    return text[:width - 1] + "…"


def human_bytes(count):
    value = float(count or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return ("%d %s" % (value, unit)) if unit == "B" else ("%.1f %s" % (value, unit))
        value /= 1024.0
    return "%.1f GB" % value


def short_name(rel):
    return (rel or "").rsplit("/", 1)[-1]


def within(child, parent):
    try:
        Path(child).resolve().relative_to(Path(parent).resolve())
        return True
    except (ValueError, OSError):
        return False


def default_export_dir(result):
    base = Path.home() / "Documents"
    if not base.is_dir():
        base = Path.home()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    label = Path(result.root).name or "resources"
    return base / "fxapK" / ("%s-%s" % (label, stamp))


class FxapkApp:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("fxapK - FiveM SQL Gap Finder")
        self.root.configure(bg=BG)
        self.root.geometry("1040x700")
        self.root.minsize(860, 560)

        self._set_icon()

        family = "Consolas" if "Consolas" in tkfont.families() else "Courier New"
        self.mono = tkfont.Font(family=family, size=11)
        self.mono_bold = tkfont.Font(family=family, size=11, weight="bold")
        self.mono_small = tkfont.Font(family=family, size=9)

        self.queue = queue.Queue()
        self.scanning = False
        self.cancel_event = None
        self.result = None
        self.include_all = False
        self.last_out = None
        self.history = []
        self.history_pos = 0
        self.settings = self._load_settings()
        self.history = self._load_history()

        self.root.report_callback_exception = self._tk_exception
        self._build()
        self._bind()
        self._pump()
        self._splash()
        self.entry.focus_set()

    # ------------------------------------------------------------------
    # chrome
    # ------------------------------------------------------------------
    def _set_icon(self):
        for folder in (Path(__file__).resolve().parent,
                       Path(getattr(__import__("sys"), "_MEIPASS", "."))):
            icon = folder / "icon.ico"
            if icon.exists():
                try:
                    self.root.iconbitmap(default=str(icon))
                    return
                except tk.TclError:
                    pass

    def _build(self):
        head = tk.Frame(self.root, bg=BG)
        head.pack(fill="x", padx=16, pady=(12, 0))
        tk.Label(head, text="fxapK", bg=BG, fg=CYAN,
                 font=tkfont.Font(family=self.mono.actual("family"), size=15,
                                  weight="bold")).pack(side="left")
        tk.Label(head, text="  v%s" % model.TOOL_VERSION, bg=BG, fg=DIM,
                 font=self.mono_small).pack(side="left", pady=(5, 0))
        tk.Label(head, text="  fiveM sql gap finder", bg=BG, fg=DIM,
                 font=self.mono_small).pack(side="left", pady=(5, 0))
        tk.Label(head, text="static  ·  no db  ·  no network  ·  read-only ",
                 bg=BG, fg=FAINT, font=self.mono_small).pack(side="right",
                                                             pady=(5, 0))

        rule = tk.Frame(self.root, bg=LINE, height=1)
        rule.pack(fill="x", padx=16, pady=(8, 0))

        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True, padx=12, pady=(10, 0))
        self.text = tk.Text(
            body, bg=BG, fg=FG, bd=0, highlightthickness=0, wrap="none",
            font=self.mono, padx=8, pady=6, cursor="arrow",
            selectbackground="#233a56", selectforeground=WHITE,
            spacing1=1, spacing3=1, insertwidth=0)
        self.text.pack(side="left", fill="both", expand=True)
        bar = tk.Scrollbar(
            body, orient="vertical", command=self.text.yview, width=11,
            bg="#1c2431", troughcolor=BG, activebackground="#2a3547",
            bd=0, highlightthickness=0, relief="flat",
            elementborderwidth=0)
        bar.pack(side="right", fill="y", padx=(4, 0))
        self.text.configure(yscrollcommand=bar.set, state="disabled")
        self._tags()

        status = tk.Frame(self.root, bg=BG)
        status.pack(fill="x", padx=18, pady=(6, 0))
        self.status_left = tk.Label(
            status, text="ready", bg=BG, fg=DIM, font=self.mono_small,
            anchor="w")
        self.status_left.pack(side="left", fill="x", expand=True)
        self.status_right = tk.Label(
            status, text="", bg=BG, fg=FAINT, font=self.mono_small,
            anchor="e")
        self.status_right.pack(side="right")

        box = tk.Frame(self.root, bg=PANEL, highlightthickness=1,
                       highlightbackground=LINE)
        box.pack(fill="x", padx=14, pady=(8, 0))
        tk.Label(box, text=" fxapk>", bg=PANEL, fg=GREEN,
                 font=self.mono_bold).pack(side="left")
        self.entry = tk.Entry(
            box, bg=PANEL, fg=WHITE, insertbackground=GREEN, bd=0,
            highlightthickness=0, font=self.mono, selectbackground="#233a56",
            selectforeground=WHITE)
        self.entry.pack(side="left", fill="x", expand=True, ipady=8)
        tk.Label(box, text="enter run · tab complete · esc stop ",
                 bg=PANEL, fg=FAINT, font=self.mono_small).pack(side="right")

        foot = tk.Frame(self.root, bg=BG)
        foot.pack(fill="x", padx=18, pady=(6, 9))
        tk.Label(foot, text="never connects to MySQL · never runs SQL · "
                            "never edits resources",
                 bg=BG, fg=FAINT, font=self.mono_small).pack(side="left")
        tk.Label(foot, text="review every scaffold · MIT ", bg=BG, fg=FAINT,
                 font=self.mono_small).pack(side="right")

    def _tags(self):
        t = self.text
        t.tag_configure("fg", foreground=FG)
        t.tag_configure("dim", foreground=DIM)
        t.tag_configure("faint", foreground=FAINT)
        t.tag_configure("ok", foreground=GREEN)
        t.tag_configure("info", foreground=CYAN)
        t.tag_configure("warn", foreground=AMBER)
        t.tag_configure("err", foreground=RED)
        t.tag_configure("head", foreground=MAGENTA, font=self.mono_bold)
        t.tag_configure("key", foreground=BLUE)
        t.tag_configure("white", foreground=WHITE, font=self.mono_bold)
        t.tag_configure("rule", foreground=LINE)
        t.tag_configure("th", foreground="#8b98ab", font=self.mono_bold)
        t.tag_configure("prompt", foreground=GREEN, font=self.mono_bold)
        t.tag_configure("cmd", foreground=WHITE)
        for index, colour in enumerate(
                ("#3fd0ec", "#5ab8f5", "#8f9df8", "#bd97f6", "#e2b3ff")):
            t.tag_configure("b%d" % index, foreground=colour,
                            font=self.mono_bold)

    def _bind(self):
        self.entry.bind("<Return>", self._submit)
        self.entry.bind("<Up>", lambda e: self._history_move(-1))
        self.entry.bind("<Down>", lambda e: self._history_move(1))
        self.entry.bind("<Tab>", self._complete)
        self.entry.bind("<Escape>", lambda e: self._escape())
        self.root.bind("<Control-l>", lambda e: self._clear())
        self.root.bind("<F1>", lambda e: self._run("help"))
        self.root.protocol("WM_DELETE_WINDOW", self._quit)

    # ------------------------------------------------------------------
    # text helpers
    # ------------------------------------------------------------------
    def write(self, chunks, newline=True):
        if isinstance(chunks, str):
            chunks = [(chunks, "fg")]
        at_bottom = self.text.yview()[1] >= 0.999
        self.text.configure(state="normal")
        for text, tag in chunks:
            self.text.insert("end", text, tag)
        if newline:
            self.text.insert("end", "\n")
        self.text.configure(state="disabled")
        if at_bottom:
            self.text.see("end")

    def echo(self, command):
        self.write([("fxapk> ", "prompt"), (command, "cmd")])

    def blank(self):
        self.text.configure(state="normal")
        self.text.insert("end", "\n")
        self.text.configure(state="disabled")
        self.text.see("end")

    def _table(self, headers, widths, rows, aligns=None, tags=None):
        aligns = aligns or ["l"] * len(headers)
        tags = tags or {}
        last = len(headers) - 1
        cells = []
        for index, (head, width) in enumerate(zip(headers, widths)):
            cells.append((head.upper().ljust(width), "th"))
            if index != last:
                cells.append(("  ", "fg"))
        self.write(cells)
        cells = []
        for index, width in enumerate(widths):
            cells.append(("─" * width + ("  " if index != last else ""),
                          "rule"))
        self.write(cells)
        for r_index, row in enumerate(rows):
            cells = []
            for c_index, (value, width, align) in enumerate(
                    zip(row, widths, aligns)):
                text = clip(value, width)
                text = text.ljust(width) if align == "l" else text.rjust(width)
                cells.append((text, tags.get((r_index, c_index), "fg")))
                if c_index != last:
                    cells.append(("  ", "fg"))
            self.write(cells)

    def _status(self, left=None, right=None):
        if left is not None:
            self.status_left.config(text=left)
        if right is not None:
            self.status_right.config(text=right)

    # ------------------------------------------------------------------
    # settings and history
    # ------------------------------------------------------------------
    def _load_settings(self):
        path = state_dir() / "settings.json"
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_settings(self):
        path = state_dir() / "settings.json"
        try:
            path.write_text(json.dumps(self.settings, indent=2),
                            encoding="utf-8")
        except OSError:
            pass

    def _load_history(self):
        path = state_dir() / "history.txt"
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        out = [line for line in lines if line.strip()][-300:]
        self.history_pos = len(out)
        return out

    def _save_history(self):
        path = state_dir() / "history.txt"
        try:
            path.write_text("\n".join(self.history[-300:]) + "\n",
                            encoding="utf-8")
        except OSError:
            pass

    def _remember(self, command):
        if command and (not self.history or self.history[-1] != command):
            self.history.append(command)
            self.history = self.history[-300:]
        self.history_pos = len(self.history)
        self._save_history()

    def _history_move(self, step):
        if not self.history:
            return "break"
        self.history_pos = max(0, min(len(self.history),
                                      self.history_pos + step))
        self.entry.delete(0, "end")
        if self.history_pos < len(self.history):
            self.entry.insert(0, self.history[self.history_pos])
            self.entry.icursor("end")
        return "break"

    def _complete(self, _event=None):
        text = self.entry.get()
        if " " in text.strip():
            return "break"
        matches = [c for c in COMMANDS if c.startswith(text.strip().lower())]
        if len(matches) == 1:
            self.entry.delete(0, "end")
            self.entry.insert(0, matches[0] + " ")
            self.entry.icursor("end")
        elif matches:
            prefix = os.path.commonprefix(matches) if hasattr(os, "path") else ""
            if prefix and prefix != text.strip():
                self.entry.delete(0, "end")
                self.entry.insert(0, prefix)
                self.entry.icursor("end")
            else:
                self.write([("  " + "   ".join(matches), "dim")])
        return "break"

    def _escape(self):
        if self.scanning:
            self.cancel_event.set()
            self._status("stopping scan…")
            self.write([("stopping - waiting for the current resource to "
                         "close", "warn")])
        else:
            self.entry.delete(0, "end")

    # ------------------------------------------------------------------
    # splash
    # ------------------------------------------------------------------
    def _splash(self):
        self.blank()
        for line, tag in zip(BANNER, BANNER_TAGS):
            self.write([(line, tag)])
        self.write([("  fiveM sql gap finder", "dim"),
                    ("  ·  v%s" % model.TOOL_VERSION, "faint")])
        self.write([("  scans resources · finds tables with no CREATE · "
                     "drafts the missing SQL", "dim")])
        self.blank()
        self.write([("  start with  ", "faint"),
                    ("scan <path to resources folder>", "info")])
        self.write([("  then        ", "faint"),
                    ("report", "info"), ("  ·  ", "faint"),
                    ("export", "info"), ("  ·  ", "faint"),
                    ("help", "info"), ("  ·  ", "faint"),
                    ("scan --all", "info"), (" for disabled folders", "faint")])
        last = (self.settings.get("last_root") or "").strip()
        if last and os.path.isdir(last):
            self.write([("  last        ", "faint"),
                        (clip(last, 88), "dim")])
            self.write([("              type ", "faint"), ("scan", "info"),
                        (" to rescan it", "faint")])
            self._status("last: %s" % clip(last, 74))
        else:
            self._status("ready")
        self.blank()

    # ------------------------------------------------------------------
    # dispatch
    # ------------------------------------------------------------------
    def _submit(self, _event=None):
        raw = self.entry.get().strip()
        self.entry.delete(0, "end")
        if not raw:
            return "break"
        self.echo(raw)
        self._remember(raw)
        self._run(raw)
        return "break"

    def _run(self, raw):
        name, _, args = raw.partition(" ")
        name = name.lower().strip()
        args = args.strip()
        handler = {
            "help": self.cmd_help, "?": self.cmd_help,
            "scan": self.cmd_scan, "stop": self.cmd_stop,
            "status": self.cmd_status, "report": self.cmd_report,
            "tables": self.cmd_tables, "resources": self.cmd_resources,
            "resource": self.cmd_resource, "dynamic": self.cmd_dynamic,
            "export": self.cmd_export, "open": self.cmd_open,
            "history": self.cmd_history, "clear": self.cmd_clear,
            "cls": self.cmd_clear, "about": self.cmd_about,
            "quit": self.cmd_quit, "exit": self.cmd_quit,
        }.get(name)
        if handler is None:
            self.write([("unknown command ", "err"), ("'%s'" % name, "cmd"),
                        ("  ·  type help", "dim")])
        else:
            handler(args)

    # ------------------------------------------------------------------
    # commands
    # ------------------------------------------------------------------
    def cmd_help(self, _args=""):
        self.blank()
        self.write([("COMMANDS", "head")])
        rows = [
            ("scan [path] [--all]", "scan a resources folder (no path = rescan last)"),
            ("stop", "cancel a running scan"),
            ("status", "last scan at a glance"),
            ("report [table]", "gap tables, column gaps, or one table in detail"),
            ("tables [filter]", "every table seen and whether a CREATE exists"),
            ("resources [filter]", "per-resource status"),
            ("resource <name>", "one resource in detail"),
            ("dynamic [filter]", "SQL assembled at runtime (reported only)"),
            ("export [dir]", "write fxapk_missing.sql, .md and .json"),
            ("open [dir]", "open the export folder"),
            ("history", "recent commands"),
            ("clear", "wipe the terminal"),
            ("about", "what fxapK is and is not"),
            ("quit", "leave"),
        ]
        for name, text in rows:
            self.write([("  %-22s" % name, "key"), (text, "dim")])
        self.blank()
        self.write([("KEYS", "head")])
        self.write([("  enter run   up/down history   tab complete   "
                     "esc stop   ctrl+l clear   F1 help", "dim")])
        self.blank()
        self.write([("EXAMPLE", "head")])
        self.write([('  scan "E:\\server\\server-data\\resources"', "fg")])
        self.write([("  report player_vehicles", "fg")])
        self.write([('  export "D:\\sql-drafts"', "fg")])
        self.blank()

    def cmd_about(self, _args=""):
        self.blank()
        self.write([("fxapK %s" % model.TOOL_VERSION, "head"),
                    ("  fiveM sql gap finder", "dim")])
        for line in (
            "static analysis for FiveM resource packs.",
            "reads fxmanifest.lua / __resource.lua, lua/js/ts, .sql and docs,",
            "pulls SQL out of string literals, and finds tables the pack uses",
            "but never creates anywhere in the tree.",
            "",
            "never connects to MySQL · never runs SQL · never edits resources · no network",
            "output is a draft · review every statement before importing.",
        ):
            self.write([(line, "dim")])
        self.blank()

    def cmd_scan(self, args):
        if self.scanning:
            self.write([("scan already running ", "warn"),
                        ("· type stop or press esc", "dim")])
            return
        raw = args.strip()
        include_all = False
        tokens = raw.split()
        if "--all" in tokens:
            include_all = True
            raw = " ".join(t for t in tokens if t != "--all").strip()
        raw = raw.strip().strip('"').strip("'")
        root = raw or (self.settings.get("last_root") or "")
        if not root:
            self.write([("usage  ", "dim"), ("scan <path to resources folder> "
                                             "[--all]", "fg")])
            return
        if not raw and self.settings.get("include_disabled"):
            include_all = True
        root = os.path.abspath(os.path.expandvars(os.path.expanduser(root)))
        if not os.path.isdir(root):
            self.write([("[err] ", "err"), ("not a folder: ", "err"),
                        (root, "cmd")])
            return

        self.include_all = include_all
        self.scanning = True
        self.cancel_event = threading.Event()
        self._status("scanning…")
        self.blank()
        self.write([("[scan] ", "info"), ("walking ", "dim"), (root, "fg")])
        self.write([("       mode  ", "faint"),
                    ("standard" if not include_all else "all folders", "dim"),
                    ("   ·   static  ·   no writes", "faint")])
        self._status("scanning · 0/0")
        threading.Thread(target=self._worker, args=(root, include_all),
                         daemon=True).start()

    def _worker(self, root, include_all):
        def progress(index, total, rel):
            self.queue.put(("progress", (index, total, rel)))
        try:
            result = scanner.scan(root, progress=progress,
                                  cancel=self.cancel_event,
                                  include_disabled=include_all)
        except Exception as exc:
            self.queue.put(("fail", str(exc)))
        else:
            self.queue.put(("done", result))

    def cmd_stop(self, _args=""):
        if not self.scanning:
            self.write([("nothing to stop.", "dim")])
            return
        self.cancel_event.set()
        self._status("stopping scan…")
        self.write([("stopping - current file closes, then the scan ends",
                     "warn")])

    def cmd_status(self, _args=""):
        result = self.result
        if result is None:
            self.write([("no scan yet  ·  ", "dim"),
                        ("scan <resources path>", "info")])
            return
        self.blank()
        self.write([("LAST SCAN", "head")])
        rows = [
            ("root", result.root),
            ("framework", result.framework
             + (" · " + ", ".join(result.frameworks) if result.frameworks else "")),
            ("driver", result.driver),
            ("mode", "all folders" if self.include_all else
             "standard (disabled folders skipped)"),
            ("started", result.started),
            ("elapsed", "%.2f s" % result.elapsed),
            ("files", "%d · %s" % (result.files_scanned,
                                   human_bytes(result.bytes_scanned))),
            ("counts", "%d resources · %d tables · %d gaps · %d fw-scoped · "
             "%d column gaps"
             % (result.counts["resources"], result.counts["tables"],
                result.counts["gaps"], result.counts["inactive_gaps"],
                result.counts["gap_columns"])),
            ("escrow", "%d resource(s)" % result.counts["escrowed"]),
            ("dynamic", "%d reference(s)" % result.counts["dynamic"]),
            ("export", str(self.last_out) if self.last_out else "not exported"),
        ]
        for key, value in rows:
            self.write([("  %-11s" % key, "faint"), (str(value), "dim")])
        if result.cancelled:
            self.write([("  cancelled ", "warn"), ("yes - results are partial",
                                                    "dim")])
        self.blank()

    def _gap_rows(self, width=32):
        rows = []
        tags = {}
        for index, table in enumerate(sorted(self.result.gaps,
                                             key=str.lower)):
            ref = self.result.gaps[table]
            rows.append((
                table,
                ref.confidence,
                str(len(ref.columns)),
                ", ".join(sorted(ref.statements)) or "-",
                ", ".join(short_name(r) for r in sorted(ref.resources)) or "-",
            ))
            tags[(index, 1)] = CONF_TAG.get(ref.confidence, "warn")
        return rows, tags

    def _print_gaps(self):
        result = self.result
        if not result.gaps:
            self.write([("no active missing tables ", "ok"),
                        ("· every referenced table has a CREATE or is "
                         "framework-scoped", "dim")])
        else:
            rows, tags = self._gap_rows()
            self.write([("GAP TABLES (%d)" % len(rows), "head")])
            self._table(["table", "conf", "cols", "statements", "referenced by"],
                        [30, 4, 4, 18, 42], rows,
                        aligns=["l", "l", "r", "l", "l"], tags=tags)
            self.write([("  type report <table> for columns and source files",
                         "faint")])
        if result.inactive_gaps:
            rows, tags = [], {}
            for index, table in enumerate(sorted(result.inactive_gaps,
                                                 key=str.lower)):
                ref = result.inactive_gaps[table]
                scopes = model.scope_summary(ref.scopes)
                rows.append((table, ref.confidence, str(len(ref.columns)),
                             scopes))
                tags[(index, 2)] = CONF_TAG.get(ref.confidence, "dim")
            self.write([("INACTIVE FRAMEWORK TABLES (%d)" % len(rows), "head")])
            self._table(["table", "conf", "cols", "only runs on"],
                        [32, 4, 4, 44], rows, aligns=["l", "l", "r", "l"],
                        tags=tags)
            self.write([("  generated, but not an active break on this server",
                         "faint")])

    def cmd_report(self, args):
        result = self.result
        if result is None:
            self.write([("no scan yet  ·  ", "dim"),
                        ("scan <resources path>", "info")])
            return
        target = args.strip().strip('"').strip("'")
        if target:
            self._report_one(target)
            return
        self.blank()
        self._print_gaps()
        self.write([("COLUMN GAPS (%d)" % len(result.column_gaps), "head")])
        if result.column_gaps:
            rows = [(g.table, g.column, g.resource,
                     ", ".join(g.existing) or "(none parsed)")
                    for g in result.column_gaps]
            self._table(["table", "column", "referenced by", "existing columns"],
                        [30, 22, 36, 36], rows)
        else:
            self.write([("  none", "dim")])
        self.write([("  export writes the review-only scaffold", "faint")])
        self.blank()

    def _report_one(self, needle):
        result = self.result
        table = next((name for name in result.gaps
                      if name.lower() == needle.lower()), None)
        pool = result.gaps
        if table is None:
            table = next((name for name in result.gaps
                          if needle.lower() in name.lower()), None)
        if table is None:
            pool = result.inactive_gaps
            table = next((name for name in pool
                          if name.lower() == needle.lower()), None)
        if table is None:
            table = next((name for name in pool
                          if needle.lower() in name.lower()), None)
        if table is not None:
            ref = pool[table]
            self.blank()
            state = "missing table" if pool is result.gaps \
                else "framework-scoped table"
            self.write([(table, "head"), ("  " + state, "warn"),
                        ("  [%s]" % ref.confidence, CONF_TAG.get(
                            ref.confidence, "warn"))])
            files = set()
            for resource in result.resources:
                if ref.name in resource.tables:
                    files |= set(resource.tables[ref.name].sources)
            self.write([("  columns        ", "faint"),
                        (", ".join(sorted(ref.columns)) or "(none parsed)",
                         "fg")])
            self.write([("  scope          ", "faint"),
                        (model.scope_summary(ref.scopes, limit=6), "dim")])
            self.write([("  statements     ", "faint"),
                        (", ".join(sorted(ref.statements)) or "-", "dim")])
            self.write([("  referenced by  ", "faint"),
                        (", ".join(sorted(ref.resources)) or "-", "dim")])
            self.write([("  source files   ", "faint"),
                        (", ".join(sorted(files)) or "-", "dim")])
            self.write([("  scaffold       ", "faint"),
                        ("commented draft" if not ref.columns
                         or ref.confidence == "LOW" or ref.dynamic
                         else "CREATE with inferred column types", "dim")])
            self.blank()
            return
        for name, schema in result.schema.items():
            if name.lower() == needle.lower() or needle.lower() in name.lower():
                self.blank()
                self.write([(name, "head"), ("  schema found", "ok")])
                self.write([("  columns  ", "faint"),
                            ("%d" % len(schema.columns), "dim")])
                self.write([("  source   ", "faint"),
                            (schema.source or "-", "dim")])
                self.write([("  resource ", "faint"),
                            (schema.resource or "-", "dim")])
                self.blank()
                return
        lower = needle.lower()
        core = next((t for t in result.core_tables if lower in t.lower()), None)
        if core:
            self.write([(core, "head"),
                        ("  framework core table - listed, not scaffolded",
                         "dim")])
        else:
            self.write([("no table matches ", "warn"), ("'%s'" % needle, "cmd")])

    def cmd_tables(self, args):
        result = self.result
        if result is None:
            self.write([("no scan yet  ·  ", "dim"),
                        ("scan <resources path>", "info")])
            return
        needle = args.strip().lower()
        merged = {}
        for resource in result.resources:
            for name, ref in resource.tables.items():
                item = merged.setdefault(name, {"conf": "LOW", "cols": set(),
                                                "source": ""})
                if model.CONF_RANK.get(ref.confidence, 0) > \
                        model.CONF_RANK.get(item["conf"], 0):
                    item["conf"] = ref.confidence
                item["cols"] |= set(ref.columns)
                if not item["source"] and ref.sources:
                    item["source"] = sorted(ref.sources)[0]
        for name, schema in result.schema.items():
            item = merged.setdefault(name, {"conf": "HIGH", "cols": set(),
                                            "source": ""})
            if not item["cols"]:
                item["cols"] = set(schema.columns)
            if not item["source"]:
                item["source"] = schema.source
        rows, tags = [], {}
        for index, name in enumerate(sorted(merged, key=str.lower)):
            item = merged[name]
            if name in result.core_tables:
                state = "core"
            elif name in result.schema:
                state = "ok"
            elif name in result.inactive_gaps:
                state = "fw"
            else:
                state = "gap"
            if needle and needle not in name.lower():
                continue
            rows.append((name, state,
                         str(len(item["cols"])) if item["cols"] else "-",
                         item["conf"] if state != "core" else "-",
                         item["source"] or "-"))
            tags[(len(rows) - 1, 1)] = {"gap": "warn", "core": "key",
                                        "fw": "info",
                                        "ok": "ok"}[state]
        self.blank()
        self.write([("TABLES (%d)" % len(rows), "head")])
        if rows:
            self._table(["table", "state", "cols", "conf", "source"],
                        [32, 7, 4, 4, 48], rows, tags=tags)
        else:
            self.write([("  no match", "dim")])
        self.blank()

    def cmd_resources(self, args):
        result = self.result
        if result is None:
            self.write([("no scan yet  ·  ", "dim"),
                        ("scan <resources path>", "info")])
            return
        needle = args.strip().lower()
        rows, tags = [], {}
        for resource in sorted(result.resources, key=lambda r: r.rel.lower()):
            if needle and needle not in resource.rel.lower():
                continue
            status = sql.resource_status(result, resource)
            sql_state = "yes" if resource.sql_files else (
                "docs" if resource.doc_sql else "no")
            rows.append((resource.rel, status, str(len(resource.tables)),
                         sql_state, str(resource.dynamic),
                         str(len(resource.errors))))
            tags[(len(rows) - 1, 1)] = {
                "GAP": "warn", "COL GAP": "warn", "NO SQL": "info",
                "OK": "ok", "ESCROW": "err", "NO DB": "faint"}.get(
                    status, "dim")
        self.blank()
        self.write([("RESOURCES (%d)" % len(rows), "head")])
        if rows:
            self._table(["resource", "status", "tables", "sql", "dyn", "err"],
                        [47, 7, 7, 5, 4, 4], rows,
                        aligns=["l", "l", "r", "l", "r", "r"], tags=tags)
        else:
            self.write([("  no match", "dim")])
        self.blank()

    def cmd_resource(self, args):
        result = self.result
        if result is None:
            self.write([("no scan yet  ·  ", "dim"),
                        ("scan <resources path>", "info")])
            return
        name = args.strip().strip('"')
        if not name:
            self.write([("usage  ", "dim"),
                        ("resource <name or part of the path>", "fg")])
            return
        resource = result.resource(name)
        if resource is None:
            self.write([("[warn] ", "warn"), ("no resource matches ", "warn"),
                        ("'%s'" % name, "cmd")])
            return
        self.blank()
        self.write([(resource.rel, "head")])
        file_label = "escrow" if resource.escrowed else "no"
        self.write([("  path       ", "faint"), (resource.path, "dim")])
        self.write([("  manifest   ", "faint"),
                    (resource.manifest or "-", "dim")])
        self.write([("  framework  ", "faint"),
                    ("%s · %s" % (resource.framework, resource.driver), "dim")])
        self.write([("  sql files  ", "faint"),
                    (", ".join(resource.sql_files) or "none", "dim")])
        if resource.doc_sql:
            self.write([("  docs sql   ", "faint"),
                        (", ".join(resource.doc_sql), "dim")])
        self.write([("  escrow     ", "faint"), (file_label, "dim")])
        self.write([("  scanned    ", "faint"),
                    ("%d files · %s" % (resource.files_scanned,
                                        human_bytes(resource.bytes_scanned)),
                     "dim")])
        if resource.tables:
            self.write([("  tables (%d)" % len(resource.tables), "head")])
            rows, tags = [], {}
            for index, table in enumerate(sorted(resource.tables,
                                                 key=str.lower)[:40]):
                ref = resource.tables[table]
                state = ("gap" if table in result.gaps else
                         ("fw" if table in result.inactive_gaps else
                          ("core" if table in result.core_tables else "ok")))
                rows.append((table, state, ref.confidence,
                             ", ".join(sorted(ref.columns)) or "-",
                             ", ".join(sorted(ref.statements)) or "-"))
                tags[(index, 1)] = {"gap": "warn", "core": "key",
                                    "fw": "info", "ok": "ok"}[state]
                tags[(index, 2)] = CONF_TAG.get(ref.confidence, "dim")
            self._table(["table", "state", "conf", "columns", "statements"],
                        [28, 6, 4, 36, 22], rows, tags=tags)
        else:
            self.write([("  tables     ", "faint"), ("none", "dim")])
        if resource.dynamic_refs:
            self.write([("  dynamic (%d)" % len(resource.dynamic_refs), "head")])
            for dynamic in resource.dynamic_refs[:8]:
                self.write([("    ", "faint"), (dynamic.snippet, "dim")])
        if resource.errors:
            self.write([("  errors", "warn")])
            for error in resource.errors[:8]:
                self.write([("    ", "faint"), (error, "warn")])
        self.blank()

    def cmd_dynamic(self, args):
        result = self.result
        if result is None:
            self.write([("no scan yet  ·  ", "dim"),
                        ("scan <resources path>", "info")])
            return
        needle = args.strip().lower()
        refs = [d for d in result.dynamic
                if not needle or needle in (d.resource + " " + d.file + " " +
                                             d.snippet).lower()]
        self.blank()
        self.write([("DYNAMIC REFERENCES (%d)" % len(refs), "head")])
        self.write([("  table names assembled at runtime - listed, never "
                     "scaffolded", "faint")])
        if not refs:
            self.write([("  none", "dim")])
        for dynamic in refs[:60]:
            self.write([("  %s" % dynamic.resource, "key"),
                        ("  ·  ", "faint"), (dynamic.file, "faint")])
            self.write([("    ", "faint"), (dynamic.snippet, "dim")])
        if len(refs) > 60:
            self.write([("  … %d more" % (len(refs) - 60), "faint")])
        self.blank()

    def cmd_export(self, args):
        result = self.result
        if result is None:
            self.write([("no scan yet  ·  ", "dim"),
                        ("scan <resources path>", "info")])
            return
        raw = args.strip().strip('"').strip("'")
        target = Path(os.path.expandvars(os.path.expanduser(raw))) if raw \
            else default_export_dir(result)
        if within(target, result.root):
            self.write([("[err] ", "err"),
                        ("that folder is inside the scanned resources tree  ·  "
                         "pick a folder outside it", "err")])
            return
        generated = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        files = {
            "fxapk_missing.sql": sql.build_scaffold(result, generated),
            "fxapk_report.md": sql.build_markdown(result, generated),
            "fxapk_report.json": sql.dump_json(result, generated) + "\n",
        }
        try:
            target.mkdir(parents=True, exist_ok=True)
            for name, body in files.items():
                (target / name).write_text(body, encoding="utf-8",
                                           newline="\n")
        except OSError as exc:
            self.write([("[err] ", "err"), ("export failed: ", "err"),
                        (str(exc), "dim")])
            return
        self.last_out = target
        self.settings["last_out"] = str(target)
        self._save_settings()
        self.blank()
        self.write([("EXPORT", "head"), ("  %d files" % len(files), "dim")])
        self.write([("  folder  ", "faint"), (str(target), "fg")])
        for name in sorted(files):
            size = (target / name).stat().st_size
            self.write([("  %-19s" % name, "key"),
                        ("%8s" % human_bytes(size), "dim")])
        self.write([("[ok] ", "ok"),
                    ("nothing was executed · no resource was touched", "dim")])
        self.write([("  next    ", "faint"),
                    ("read fxapk_report.md, edit fxapk_missing.sql, then "
                     "import by hand", "dim")])
        self.blank()
        self._status("exported to %s" % clip(str(target), 70))

    def cmd_open(self, args):
        raw = args.strip().strip('"').strip("'")
        if raw:
            target = Path(os.path.expandvars(os.path.expanduser(raw)))
        elif self.last_out:
            target = Path(self.last_out)
        elif self.settings.get("last_out"):
            target = Path(self.settings["last_out"])
        else:
            target = None
        if target is None or not target.exists():
            self.write([("[warn] ", "warn"),
                        ("nothing exported yet  ·  run ", "warn"),
                        ("export", "cmd"), (" first", "warn")])
            return
        try:
            os.startfile(str(target))          # noqa: S606 - Windows shell open
            self.write([("[info] ", "info"), ("opened ", "dim"),
                        (str(target), "fg")])
        except OSError as exc:
            self.write([("[err] ", "err"), ("could not open: ", "err"),
                        (str(exc), "dim")])

    def cmd_history(self, _args=""):
        if not self.history:
            self.write([("history is empty.", "dim")])
            return
        self.blank()
        self.write([("HISTORY", "head")])
        for index, command in enumerate(self.history[-20:], 1):
            self.write([("  %3d  " % index, "faint"), (command, "dim")])
        self.blank()

    def cmd_clear(self, _args=""):
        self._clear()

    def _clear(self):
        self.text.configure(state="normal")
        self.text.delete("1.0", "end")
        self.text.configure(state="disabled")

    def cmd_quit(self, _args=""):
        self._quit()

    def _quit(self):
        if self.scanning and self.cancel_event is not None:
            self.cancel_event.set()
        self._save_settings()
        self.root.destroy()

    # ------------------------------------------------------------------
    # worker events
    # ------------------------------------------------------------------
    def _pump(self):
        try:
            while True:
                kind, payload = self.queue.get_nowait()
                if kind == "progress":
                    self._progress(*payload)
                elif kind == "done":
                    self._done(payload)
                elif kind == "fail":
                    self._fail(payload)
        except queue.Empty:
            pass
        try:
            self.root.after(60, self._pump)
        except tk.TclError:
            pass

    def _progress(self, index, total, rel):
        if not self.scanning:
            return
        if index < 0:
            self._status("discovering resources…")
            return
        if total <= 0:
            return
        pct = int(index * 100 / total)
        fill = int(round(pct / 100 * 20))
        bar = "█" * fill + "░" * (20 - fill)
        self._status("scanning %d/%d %s %3d%%  %s"
                     % (index, total, bar, pct, clip(rel, 46)))

    def _done(self, result):
        self.scanning = False
        self.cancel_event = None
        self.result = result
        self.settings["last_root"] = result.root
        self.settings["include_disabled"] = bool(self.include_all)
        self._save_settings()
        counts = result.counts

        self.blank()
        if result.cancelled:
            self.write([("[stop] ", "warn"),
                        ("scan cancelled · partial results kept", "warn")])
        else:
            self.write([("[done] ", "ok"),
                        ("%.2f s" % result.elapsed, "dim")])
        self.write([("  %-12s" % "root", "faint"), (result.root, "fg")])
        self.write([("  %-12s" % "framework", "faint"),
                    ("%s  ·  %s" % (result.framework, result.driver), "dim")])
        self.write([("  %-12s" % "resources", "faint"),
                    ("%d  ·  %d tables  ·  %d with sql  ·  %d missing sql"
                     % (counts["resources"], counts["tables"],
                        counts["with_sql"], counts["missing_sql"]), "dim")])
        self.write([("  %-12s" % "gaps", "faint"),
                    ("%d active  ·  %d fw-scoped  ·  %d column gaps  ·  "
                     "%d dynamic refs  ·  %d escrowed"
                     % (counts["gaps"], counts["inactive_gaps"],
                        counts["gap_columns"], counts["dynamic"],
                        counts["escrowed"]), "dim")])
        for error in result.errors[:5]:
            self.write([("  [warn] ", "warn"), (clip(error, 100), "dim")])
        self.blank()

        if result.gaps:
            self._print_gaps()
        if result.column_gaps:
            self.write([("column gaps  ", "head"),
                        ("%d  ·  report lists them" % len(result.column_gaps),
                         "dim")])
        self.write([("  next  ", "faint"), ("report", "info"),
                    ("  ·  ", "faint"), ("tables", "info"),
                    ("  ·  ", "faint"), ("export", "info")])
        self.blank()

        self._status("scan complete · type report, tables or export",
                     "%d res · %d tables · %d gaps · %d fw"
                     % (counts["resources"], counts["tables"],
                        counts["gaps"], counts["inactive_gaps"]))

    def _fail(self, message):
        self.scanning = False
        self.cancel_event = None
        self.write([("[err] ", "err"), ("scan failed: ", "err"),
                    (clip(message, 160), "dim")])
        self._status("scan failed", "")

    def _tk_exception(self, exc_type, exc, tb):
        self.write([("[err] ", "err"), ("%s: %s" % (exc_type.__name__, exc),
                                         "err")])
        for line in traceback.format_exception(exc_type, exc, tb)[-3:]:
            self.write([("  " + clip(line.rstrip(), 150), "faint")])
        self._status("error - see terminal", "")

    def run(self):
        self.root.mainloop()


def launch():
    FxapkApp().run()


if __name__ == "__main__":
    launch()
