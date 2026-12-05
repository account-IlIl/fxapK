"""fxapK - FiveM SQL gap finder.

GUI by default. Headless mode:

    fxapk --scan <resources folder> [--out <dir>] [--all] [--json]

Exit codes:
    0  scan completed
    1  scan completed but no resources were found
    2  bad arguments / unreadable folder / refused output folder
"""
import argparse
import os
import sys
import traceback
from datetime import datetime
from pathlib import Path

import fxapk_model as model
import fxapk_scan as scanner
import fxapk_sql as sql


def state_dir():
    base = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA")
    root = Path(base) / "fxapK" if base else Path.home() / ".fxapk"
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return root


def write_crash_log(exc_type, exc, tb):
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    body = "".join(traceback.format_exception(exc_type, exc, tb))
    header = "fxapK crash report - %s\nversion %s\n\n" % (
        stamp, model.TOOL_VERSION)
    for folder in (state_dir(), Path(sys.executable).resolve().parent
                   if getattr(sys, "frozen", False) else None):
        if folder is None:
            continue
        try:
            path = Path(folder) / "fxapk-crash.log"
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(header + body + "\n")
            return path
        except OSError:
            continue
    return None


def _excepthook(exc_type, exc, tb):
    write_crash_log(exc_type, exc, tb)
    sys.__excepthook__(exc_type, exc, tb)


def within(child, parent):
    try:
        Path(child).resolve().relative_to(Path(parent).resolve())
        return True
    except (ValueError, OSError):
        return False


def human_bytes(count):
    value = float(count or 0)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return ("%d B" % value) if unit == "B" else ("%.1f %s" % (value, unit))
        value /= 1024.0
    return "%.1f GB" % value


def print_summary(result, out_dir=None, files=None):
    counts = result.counts
    print("fxapK %s - fiveM sql gap finder" % model.TOOL_VERSION)
    print("root       %s" % result.root)
    print("framework  %s | %s" % (result.framework, result.driver))
    mode = "all folders" if getattr(result, "include_disabled", False) \
        else "standard (disabled folders skipped)"
    print("mode       %s" % mode)
    print("elapsed    %.2f s" % result.elapsed)
    print("")
    print("%d resources | %d tables | %d gaps | %d fw-scoped"
          % (counts["resources"], counts["tables"], counts["gaps"],
             counts["inactive_gaps"]))
    print("%d with sql | %d missing sql | %d column gaps | %d dynamic | "
          "%d escrowed"
          % (counts["with_sql"], counts["missing_sql"],
             counts["gap_columns"], counts["dynamic"], counts["escrowed"]))
    print("")

    if result.gaps:
        print("GAP TABLES (%d)" % len(result.gaps))
        print("  %-30s %-5s %-5s %-18s %s"
              % ("table", "conf", "cols", "statements", "referenced by"))
        for name in sorted(result.gaps, key=str.lower):
            ref = result.gaps[name]
            print("  %-30s %-5s %-5d %-18s %s"
                  % (name, ref.confidence, len(ref.columns),
                     ", ".join(sorted(ref.statements)) or "-",
                     ", ".join(sorted(ref.resources)) or "-"))
        print("")
    else:
        print("no active missing tables - references are framework-scoped")
        print("")

    if result.inactive_gaps:
        print("INACTIVE FRAMEWORK TABLES (%d)" % len(result.inactive_gaps))
        for name in sorted(result.inactive_gaps, key=str.lower):
            ref = result.inactive_gaps[name]
            scopes = model.scope_summary(ref.scopes)
            print("  %-30s %-5s %-5d %s"
                  % (name, ref.confidence, len(ref.columns), scopes))
        print("")

    if result.column_gaps:
        print("COLUMN GAPS (%d)" % len(result.column_gaps))
        for gap in result.column_gaps:
            print("  %s.%s  (%s)" % (gap.table, gap.column, gap.resource))
        print("")

    errors = list(result.errors)
    for resource in result.resources:
        errors.extend("%s: %s" % (resource.rel, e) for e in resource.errors)
    if errors:
        print("WARNINGS (%d)" % len(errors))
        for error in errors[:20]:
            print("  %s" % error)
        if len(errors) > 20:
            print("  ... %d more" % (len(errors) - 20))
        print("")

    if out_dir and files:
        print("exported to %s" % out_dir)
        for name in sorted(files):
            print("  %-19s %8s" % (name, human_bytes(os.path.getsize(
                os.path.join(str(out_dir), name)))))
        print("")
    print("static analysis only - review every scaffold before importing.")


def attach_console():
    """Windowed exe + --scan: give print() a console to land in."""
    if sys.stdout is not None:
        return
    try:
        import ctypes
        ctypes.windll.kernel32.AllocConsole()
        sys.stdout = open("CONOUT$", "w", encoding="utf-8", buffering=1)
        sys.stderr = open("CONOUT$", "w", encoding="utf-8", buffering=1)
    except Exception:
        pass


def run_headless(args):
    attach_console()
    root = os.path.abspath(os.path.expandvars(os.path.expanduser(args.scan)))
    if not os.path.isdir(root):
        print("error: not a folder: %s" % root, file=sys.stderr)
        return 2
    try:
        result = scanner.scan(root, include_disabled=args.all)
    except Exception as exc:                     # noqa: BLE001 - CLI boundary
        print("error: %s" % exc, file=sys.stderr)
        write_crash_log(type(exc), exc, exc.__traceback__)
        return 2

    result.include_disabled = bool(args.all)
    if result.counts["resources"] == 0:
        for error in result.errors:
            print("error: %s" % error, file=sys.stderr)
        if not result.errors:
            print("error: no resources found under %s" % root,
                  file=sys.stderr)
        return 1

    generated = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    out_dir, files = None, None
    if args.out:
        out_dir = Path(os.path.expandvars(os.path.expanduser(args.out)))
        if within(out_dir, root):
            print("error: output folder is inside the scanned resources "
                  "tree; pick a folder outside it", file=sys.stderr)
            return 2
        files = {
            "fxapk_missing.sql": sql.build_scaffold(result, generated),
            "fxapk_report.md": sql.build_markdown(result, generated),
            "fxapk_report.json": sql.dump_json(result, generated) + "\n",
        }
        try:
            out_dir.mkdir(parents=True, exist_ok=True)
            for name, body in files.items():
                (out_dir / name).write_text(body, encoding="utf-8",
                                           newline="\n")
        except OSError as exc:
            print("error: could not write export: %s" % exc, file=sys.stderr)
            return 2

    if args.json:
        print(sql.dump_json(result, generated))
    elif not args.quiet:
        print_summary(result, out_dir, files)
    else:
        print("%d resources | %d gaps | %d column gaps | %.2f s"
              % (result.counts["resources"], result.counts["gaps"],
                 result.counts["gap_columns"], result.elapsed))
    return 0


def build_parser():
    parser = argparse.ArgumentParser(
        prog="fxapK",
        description="Static FiveM resource SQL scanner. Never connects to "
                    "MySQL, never runs SQL, never edits resources.")
    parser.add_argument("--scan", metavar="PATH",
                        help="resources folder to scan; omit to launch the GUI")
    parser.add_argument("--out", metavar="DIR",
                        help="write fxapk_missing.sql, fxapk_report.md and "
                             "fxapk_report.json here")
    parser.add_argument("--all", action="store_true",
                        help="include [disabled]/[unused]/[old]/[archive]/"
                             "[backup] folders")
    parser.add_argument("--json", action="store_true",
                        help="print the JSON report instead of the summary")
    parser.add_argument("-q", "--quiet", action="store_true",
                        help="one summary line only")
    parser.add_argument("--version", action="version",
                        version="fxapK %s" % model.TOOL_VERSION)
    parser.add_argument("--gui", action="store_true",
                        help="force the GUI even when no arguments are given")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.out and not args.scan:
        parser.error("--out needs --scan")
    if args.scan:
        return run_headless(args)
    from fxapk_ui import launch
    launch()
    return 0


if __name__ == "__main__":
    sys.excepthook = _excepthook
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except BaseException:
        exc_type, exc, tb = sys.exc_info()
        path = write_crash_log(exc_type, exc, tb)
        if getattr(sys, "frozen", False):
            try:
                import tkinter.messagebox as messagebox
                messagebox.showerror(
                    "fxapK crashed",
                    "fxapK hit an error.\n\n%s\n\nDetails: %s"
                    % (exc, path or "could not write a crash log"))
            except Exception:
                pass
        else:
            traceback.print_exc()
        sys.exit(1)
