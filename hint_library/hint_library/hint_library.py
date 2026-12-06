#!/usr/bin/env python3
"""
Oracle SQL hint-library script.

Step 1  parse_sql()        - parse input SQL to detect tables, joins and filters
Step 2  suggest_hints()    - map the detected patterns to hint templates (hint_rules.json)
Step 3  apply_hints()      - generate modified SQL with the hints attached
Step 4  run_tests()        - test against sample queries and log plan changes
                             (offline = log the hint changes; with --db = log EXPLAIN PLAN diffs)

Usage:
  python hint_library.py "SELECT ... FROM ..."          # suggest + print hinted SQL
  python hint_library.py -f sample_queries.sql          # all ';'-separated queries in a file
  python hint_library.py -f sample_queries.sql --log    # also write plan_changes.log
  python hint_library.py -f sample_queries.sql --db user/pass@host:1521/service   # real plans
"""
import argparse
import difflib
import json
import logging
import os
import re
import sys

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
RULES_FILE = os.path.join(BASE_DIR, "hint_rules.json")
STATS_FILE = os.path.join(BASE_DIR, "table_stats.json")
LOG_FILE = os.path.join(BASE_DIR, "plan_changes.log")

KEYWORDS = {"where", "group", "order", "having", "fetch", "connect", "union",
            "minus", "intersect", "on", "inner", "left", "right", "full", "cross",
            "join", "natural", "using", "start", "model"}


# ------------------------------------------------------------------ Step 1: parse
def _strip(sql):
    sql = re.sub(r"--[^\n]*", " ", sql)
    sql = re.sub(r"/\*(?!\+).*?\*/", " ", sql, flags=re.S)  # keep existing hints
    return re.sub(r"\s+", " ", sql).strip().rstrip(";")


def _top_level_split(text, sep_regex):
    """Split on a regex only at parenthesis depth 0."""
    parts, depth, last = [], 0, 0
    for m in re.finditer(r"\(|\)|" + sep_regex, text, flags=re.I):
        tok = m.group(0)
        if tok == "(":
            depth += 1
        elif tok == ")":
            depth -= 1
        elif depth == 0:
            parts.append(text[last:m.start()])
            last = m.end()
    parts.append(text[last:])
    return [p.strip() for p in parts if p.strip()]


def _clause(sql, start_kw, end_kws):
    m = re.search(r"\b" + start_kw + r"\b", sql, flags=re.I)
    if not m:
        return ""
    rest = sql[m.end():]
    depth = 0
    for i, ch in enumerate(rest):
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif depth == 0:
            for kw in end_kws:
                if re.match(r"\b" + kw + r"\b", rest[i:], flags=re.I) and (i == 0 or rest[i - 1] == " "):
                    return rest[:i].strip()
    return rest.strip()


def parse_sql(sql):
    s = _strip(sql)
    info = {"sql": s, "tables": [], "joins": [], "filters": [],
            "group_by": bool(re.search(r"\bgroup\s+by\b", s, re.I)),
            "order_by": bool(re.search(r"\border\s+by\b", s, re.I)),
            "distinct": bool(re.match(r"select\s+distinct\b", s, re.I)),
            "aggregate": bool(re.search(r"\b(count|sum|avg|min|max)\s*\(", s, re.I)),
            "row_limit": bool(re.search(r"\brownum\s*<=?\s*\d+|\bfetch\s+first\s+\d+", s, re.I)),
            "subquery": bool(re.search(r"\(\s*select\b", s, re.I)),
            "is_select": bool(re.match(r"\s*select\b", s, re.I))}
    if not info["is_select"]:
        return info

    from_txt = _clause(s, "from", ["where", "group", "order", "having", "fetch", "connect", "union", "minus"])
    where_txt = _clause(s, "where", ["group", "order", "having", "fetch", "connect", "union", "minus"])

    # tables (explicit JOIN ... ON and comma joins)
    pieces = _top_level_split(from_txt,
                              r"\b(?:(?:inner|left(?:\s+outer)?|right(?:\s+outer)?|full(?:\s+outer)?|cross)\s+)?join\b|,")
    for piece in pieces:
        on_m = re.search(r"\bon\b(.*)$", piece, flags=re.I)
        tbl_part = re.split(r"\bon\b", piece, flags=re.I)[0].strip()
        m = re.match(r"([A-Za-z_][\w$#.]*)(?:\s+(?:as\s+)?([A-Za-z_]\w*))?$", tbl_part, flags=re.I)
        if not m:
            continue
        name, alias = m.group(1), m.group(2)
        if alias and alias.lower() in KEYWORDS:
            alias = None
        info["tables"].append({"name": name.upper().split(".")[-1], "alias": (alias or name.split(".")[-1]).upper()})
        if on_m:
            for pred in _top_level_split(on_m.group(1), r"\band\b"):
                m2 = re.match(r"([\w.]+)\s*=\s*([\w.]+)$", pred.strip("() "))
                if m2:
                    info["joins"].append((m2.group(1).upper(), m2.group(2).upper()))

    # filters / implicit joins from WHERE
    for pred in _top_level_split(where_txt, r"\band\b") if where_txt else []:
        p = pred.strip()
        m = re.match(r"\(?\s*([A-Za-z_][\w.]*)\s*(=|<>|!=|>=|<=|>|<)\s*(.+?)\)?$", p)
        if m and re.match(r"^[A-Za-z_][\w.]*$", m.group(3)) and m.group(2) == "=" \
                and not m.group(3).upper() in ("NULL", "SYSDATE"):
            info["joins"].append((m.group(1).upper(), m.group(3).upper()))
            continue
        m = re.match(r"\(?\s*([A-Za-z_][\w.]*)\s+(not\s+like|like|between|not\s+in|in|is\s+null|is\s+not\s+null)\b(.*)", p, flags=re.I)
        if m:
            op, val = m.group(2).lower(), m.group(3).strip()
            f = {"column": m.group(1).upper(), "op": op.replace("  ", " ")}
            if "like" in op:
                lit = re.match(r"'(.*?)'", val)
                f["leading_wildcard"] = bool(lit and lit.group(1)[:1] in "%_")
            info["filters"].append(f)
            continue
        m = re.match(r"\(?\s*(?:upper|lower|trunc|to_char|substr|nvl)\s*\(\s*([\w.]+)", p, flags=re.I)
        if m:
            info["filters"].append({"column": m.group(1).upper(), "op": "function"})
            continue
        if m := re.match(r"\(?\s*([A-Za-z_][\w.]*)\s*(=|<>|!=|>=|<=|>|<)\s*(.+?)\)?$", p):
            info["filters"].append({"column": m.group(1).upper(), "op": m.group(2)})
    return info


def _alias_of(col, info):
    """Return alias a column belongs to (works for qualified columns, or single-table queries)."""
    if "." in col:
        q = col.split(".")[0]
        for t in info["tables"]:
            if q in (t["alias"], t["name"]):
                return t["alias"]
    if len(info["tables"]) == 1:
        return info["tables"][0]["alias"]
    return None


# ------------------------------------------------------------------ Step 2: map patterns -> hints
def load_json(path, default):
    if os.path.exists(path):
        with open(path) as fh:
            return json.load(fh)
    return default


def suggest_hints(info, rules=None, stats=None):
    """Return list of (rule_id, description, [hint strings])."""
    rules = rules or load_json(RULES_FILE, {})
    stats = stats or load_json(STATS_FILE, {})
    if not info["is_select"]:
        return []
    T = info["tables"]
    out = []

    def size(t):
        return stats.get(t["name"], "LARGE").upper()

    def fill(rule, **kw):
        return [h.format(**kw) for h in rules[rule]["hints"]]

    def add(rule, **kw):
        out.append((rule, rules[rule]["description"], fill(rule, **kw)))

    eq_filters = [f for f in info["filters"] if f["op"] in ("=", "in", "between")]
    sel_aliases = {_alias_of(f["column"], info) for f in eq_filters} - {None}

    # R_FULL_LIKE: LIKE '%x' cannot use an index
    for f in info["filters"]:
        if f.get("leading_wildcard"):
            a = _alias_of(f["column"], info)
            if a:
                add("FULL_LEADING_WILDCARD", alias=a)
    # R_FULL_FUNC: function on a column prevents index use
    for f in info["filters"]:
        if f["op"] == "function":
            a = _alias_of(f["column"], info)
            if a:
                add("FULL_FUNCTION_ON_COLUMN", alias=a)

    if len(T) == 1:
        a = T[0]["alias"]
        if eq_filters and not any(r[0].startswith("FULL") for r in out):
            add("INDEX_SELECTIVE_FILTER", alias=a)
        elif not info["filters"] and (info["aggregate"] or info["group_by"]) and size(T[0]) == "LARGE":
            add("PARALLEL_FULL_SCAN_AGG", alias=a)
    elif len(T) >= 2:
        pair_done = False
        if len(T) == 2 and info["joins"]:
            small = [t for t in T if size(t) == "SMALL"]
            large = [t for t in T if size(t) == "LARGE"]
            if small and large:
                add("NL_SMALL_DRIVES_LARGE", driver=small[0]["alias"], inner=large[0]["alias"])
                pair_done = True
            elif len(large) == 2:
                if sel_aliases and not eq_filters == []:
                    drv = next(iter(sel_aliases))
                    inner = next(t["alias"] for t in T if t["alias"] != drv)
                    add("NL_FILTERED_DRIVES", driver=drv, inner=inner)
                else:
                    add("HASH_JOIN_LARGE", driver=T[0]["alias"], inner=T[1]["alias"])
                pair_done = True
        if not pair_done and len(T) >= 3 and info["joins"]:
            order = " ".join(t["alias"] for t in T)
            add("LEADING_MULTI_JOIN", order=order, inner=T[-1]["alias"])
        if not info["joins"]:
            out.append(("CARTESIAN_WARNING", "No join predicate detected between tables (possible cartesian product)", []))

    if info["row_limit"]:
        add("FIRST_ROWS_LIMIT")
    elif info["order_by"] and not info["aggregate"] and not info["group_by"] and eq_filters:
        pass
    if info["subquery"] and re.search(r"\b(exists|in)\s*\(\s*select\b", info["sql"], re.I):
        out.append(("SUBQUERY_NOTE", "EXISTS/IN subquery detected: consider UNNEST hint inside the subquery (not auto-applied)", []))
    return out


# ------------------------------------------------------------------ Step 3: generate modified SQL
def apply_hints(sql, suggestions):
    hints = []
    for _, _, hs in suggestions:
        for h in hs:
            if h not in hints:
                hints.append(h)
    s = _strip(sql)
    if not hints:
        return s
    hint_txt = " ".join(hints)
    m = re.match(r"(select)\s*/\*\+(.*?)\*/", s, flags=re.I)
    if m:                                    # merge with an existing hint block
        existing = m.group(2).strip()
        new = [h for h in hints if h.upper() not in existing.upper()]
        return s[:m.start(2)] + " " + existing + " " + " ".join(new) + " " + s[m.end(2):] if new else s
    return re.sub(r"^select\b", f"SELECT /*+ {hint_txt} */", s, count=1, flags=re.I)


def advise(sql):
    info = parse_sql(sql)
    sug = suggest_hints(info)
    return info, sug, apply_hints(sql, sug)


# ------------------------------------------------------------------ Step 4: test & log plan changes
def get_plan(cur, sql):
    cur.execute("EXPLAIN PLAN FOR " + sql)
    cur.execute("SELECT plan_table_output FROM TABLE(DBMS_XPLAN.DISPLAY(NULL,NULL,'BASIC'))")
    return [r[0] for r in cur.fetchall()]


def split_queries(text):
    text = re.sub(r"--[^\n]*", "", text)
    return [q.strip() for q in text.split(";") if q.strip()]


def run_tests(queries, log=False, dsn=None):
    logger = logging.getLogger("plan_changes")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    if log:
        fh = logging.FileHandler(LOG_FILE, mode="w")
        fh.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
        logger.addHandler(fh)

    conn = cur = None
    if dsn:
        import oracledb
        user, rest = dsn.split("/", 1)
        pwd, host = rest.rsplit("@", 1)
        conn = oracledb.connect(user=user, password=pwd, dsn=host)
        cur = conn.cursor()

    results = []
    for i, q in enumerate(queries, 1):
        info, sug, new_sql = advise(q)
        rules = [r[0] for r in sug]
        lines = [f"--- Query {i} ---", f"ORIGINAL : {info['sql']}",
                 f"RULES    : {', '.join(rules) or 'none'}", f"HINTED   : {new_sql}"]
        status = "NO_CHANGE" if new_sql == info["sql"] else "HINT_ADDED"
        if cur:
            try:
                p1, p2 = get_plan(cur, info["sql"]), get_plan(cur, new_sql)
                diff = [d for d in difflib.unified_diff(p1, p2, "original", "hinted", lineterm="", n=0)
                        if not d.startswith(("---", "+++", "@@"))]
                status = "PLAN_CHANGED" if diff else "PLAN_SAME"
                lines.append("PLAN DIFF:" + ("\n  " + "\n  ".join(diff) if diff else " (identical)"))
            except Exception as exc:  # noqa: BLE001
                lines.append(f"PLAN ERROR: {exc}")
                status = "PLAN_ERROR"
        else:
            lines.append("PLAN     : (offline mode - run with --db to capture EXPLAIN PLAN)")
        lines.append(f"STATUS   : {status}")
        block = "\n".join(lines)
        print(block + "\n")
        logger.info("\n" + block)
        results.append((i, rules, new_sql, status))
    if conn:
        conn.close()
    return results


def main():
    ap = argparse.ArgumentParser(description="Oracle SQL hint library")
    ap.add_argument("sql", nargs="?", help="SQL statement")
    ap.add_argument("-f", "--file", help="file with ';'-separated queries")
    ap.add_argument("--log", action="store_true", help="write plan_changes.log")
    ap.add_argument("--db", help="user/password@host:port/service for real EXPLAIN PLAN")
    a = ap.parse_args()
    if a.file:
        with open(a.file) as fh:
            qs = split_queries(fh.read())
    elif a.sql:
        qs = [a.sql]
    else:
        ap.print_help()
        sys.exit(1)
    run_tests(qs, log=a.log or bool(a.db), dsn=a.db)


if __name__ == "__main__":
    main()
