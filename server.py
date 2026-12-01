"""
Modna Kiecka BigQuery MCP Server
================================
Wierna kopia serwera MCP platformy danych AIO dla JEDNEGO projektu:
hurtownia AIO w BigQuery klienta Modna Kiecka.

Roznice vs oryginalna platforma:
- brak multi-projektowosci (list_projects) — serwer jest przypisany do projektu
  Modna Kiecka; load_project nie przyjmuje argumentow,
- dokumentacja AIO jest wbudowana lokalnie w docs/ (kopia 1:1),
  a sciezki tabel w przykladach SQL sa podmieniane w locie na fizyczne
  nazwy z sufiksem projektu,
- kontekst biznesowy (business context + context log) czytany z datasetu
  `kontekst` w BigQuery klienta (publikuje go repo kontekstowe; tresc nie jest
  czescia tego publicznego repo).

Konfiguracja przez zmienne srodowiskowe:
  GOOGLE_APPLICATION_CREDENTIALS  sciezka do klucza JSON service account
  BQ_MAX_BYTES_BILLED             limit skanu na zapytanie (domyslnie 4 GB)
"""

import json
import os
import re
import time
import unicodedata
from pathlib import Path

from mcp.server.fastmcp import FastMCP

GCP_PROJECT_ID = "bq-modnakiecka"
DATASET_ID = "witcloud_qfmdjgmqib6ghnpoimik"
AIO_SUFFIX = "_szdsp"
MAX_BYTES_BILLED = int(os.environ.get("BQ_MAX_BYTES_BILLED", str(4 * 1024**3)))
DOCS_DIR = Path(__file__).parent / "docs"

# Nazwy logiczne uzywane w dokumentacji AIO -> fizyczne tabele w BQ.
# Dokumentacja historycznie uzywa nazw bez "4" i z "orders_products".
DOC_TABLE_MAP = {
    "aio_ad_systems": "aio_ad_systems" + AIO_SUFFIX,
    "aio_ecommerce_orders": "aio_ecommerce_orders" + AIO_SUFFIX,
    "aio_ecommerce_orders_products": "aio_ecommerce_order_products" + AIO_SUFFIX,
    "aio_ecommerce_order_products": "aio_ecommerce_order_products" + AIO_SUFFIX,
    "aio_ga_sessions": "aio_ga4_sessions" + AIO_SUFFIX,
    "aio_ga4_sessions": "aio_ga4_sessions" + AIO_SUFFIX,
    "aio_ga_orders": "aio_ga4_orders" + AIO_SUFFIX,
    "aio_ga4_orders": "aio_ga4_orders" + AIO_SUFFIX,
    "aio_ga_products": "aio_ga4_products" + AIO_SUFFIX,
    "aio_ga4_products": "aio_ga4_products" + AIO_SUFFIX,
    "aio_ga_attribution_paths": "aio_ga4_attribution_paths" + AIO_SUFFIX,
    "aio_ga4_attribution_paths": "aio_ga4_attribution_paths" + AIO_SUFFIX,
    "aio_ga_attribution_summary": "aio_ga4_attribution_summary" + AIO_SUFFIX,
    "aio_ga4_attribution_summary": "aio_ga4_attribution_summary" + AIO_SUFFIX,
    "aio_main": "aio_main" + AIO_SUFFIX,
    "aio_search_console": "aio_search_console" + AIO_SUFFIX,
}

CONTEXT_DATASET = "kontekst"   # tabele: dokumenty, context_log (publikowane z repo kontekstowego)
CONTEXT_TTL_S = 600

INSTRUCTIONS = """Serwer hurtowni danych Modnej Kiecki (BigQuery, tylko odczyt).
1. Zawsze zacznij od load_project - zwraca kontekst biznesowy firmy (kanaly sprzedazy,
   w tym aplikacja mobilna, jakie dane mamy i jakich nie mamy, zrodla prawdy, projekty
   w toku, ostatnie wnioski i hipotezy). Traktuj go jako wiedze bazowa.
2. Zanim napiszesz, ze czegos nie ma, nie wiadomo albo nie bylo analizowane - sprawdz
   search_context. Kontekst ma pierwszenstwo przed domyslami i przed ogolna dokumentacja.
3. Szczegoly obszaru: read_document("kontekst/<obszar>"); dokumenty glebokie (raporty,
   analizy, opis tabel): slug ze sciezki repo, np. "bq/docs/mobile-app".
4. Liczby licz z hurtowni wedlug zrodel prawdy z kontekstu; podawaj okres, zrodlo i definicje."""

mcp = FastMCP("modnakiecka-bq", instructions=INSTRUCTIONS)

_bq_client = None


def _client():
    global _bq_client
    if _bq_client is None:
        from google.cloud import bigquery
        _bq_client = bigquery.Client(project=GCP_PROJECT_ID)
    return _bq_client


_FORBIDDEN_SQL = re.compile(
    r"\b(INSERT|UPDATE|DELETE|MERGE|CREATE|DROP|ALTER|TRUNCATE|GRANT|REVOKE|CALL|EXPORT)\b",
    re.IGNORECASE,
)
_DOC_PATH_RE = re.compile(r"witcloud_\{[^}]+\}\.(aio_[a-z0-9_]+)")


def _strip_sql_comments(sql: str) -> str:
    sql = re.sub(r"--[^\n]*", " ", sql)
    sql = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    return sql.strip()


def _localize_doc(content: str) -> str:
    """Podmienia placeholdery `witcloud_{project-id}.aio_x` z dokumentacji AIO
    na pelne fizyczne sciezki tego projektu."""

    def repl(m):
        logical = m.group(1)
        physical = DOC_TABLE_MAP.get(logical, logical + AIO_SUFFIX)
        return f"{GCP_PROJECT_ID}.{DATASET_ID}.{physical}"

    return _DOC_PATH_RE.sub(repl, content)


def _base_table_name(table_id: str) -> str | None:
    if table_id.endswith(AIO_SUFFIX):
        return table_id[: -len(AIO_SUFFIX)]
    return None


_ctx = {"t": 0.0, "docs": [], "log": [], "error": None}


def _norm(text: str) -> str:
    t = unicodedata.normalize("NFKD", (text or "").replace("ł", "l").replace("Ł", "L"))
    return "".join(c for c in t if not unicodedata.combining(c)).lower()


def _slug(text: str) -> str:
    s = re.sub(r"\.md$", "", _norm(text).replace("\\", "/").strip("/ "))
    return re.sub(r"[^a-z0-9/_-]+", "-", s).strip("-")


def _context():
    """Dokumenty i context log z datasetu `kontekst` (tabledata.list - bez kosztu
    zapytan), cache na CONTEXT_TTL_S. Blad nie psuje serwera - zwraca to, co jest."""
    if time.time() - _ctx["t"] < CONTEXT_TTL_S and _ctx["docs"]:
        return _ctx["docs"], _ctx["log"]
    try:
        c = _client()
        docs = [dict(r) for r in c.list_rows(f"{GCP_PROJECT_ID}.{CONTEXT_DATASET}.dokumenty")]
        log = [dict(r) for r in c.list_rows(f"{GCP_PROJECT_ID}.{CONTEXT_DATASET}.context_log")]
        docs.sort(key=lambda d: (d.get("poziom") or 0, d.get("slug") or ""))
        _ctx.update(t=time.time(), docs=docs, log=log, error=None)
    except Exception as e:  # noqa: BLE001
        _ctx.update(t=time.time(), error=str(e)[:300])
    return _ctx["docs"], _ctx["log"]


def _context_doc(slug: str):
    want = _slug(slug)
    for d in _context()[0]:
        if want in (d.get("slug"), _slug(d.get("sciezka") or "")):
            return d
    return None


def _terms(query: str) -> list[str]:
    # proste "stemowanie" dla polskiego: prefiks 5 znakow (aplikacja/aplikacji -> aplik)
    out = []
    for w in re.findall(r"[a-z0-9_]+", _norm(query)):
        if len(w) >= 3:
            out.append(w[:5] if len(w) > 5 else w)
    return out


@mcp.tool()
def load_project() -> str:
    """Call this tool first. Loads the Modna Kiecka project. Returns BigQuery
    identifiers (googleCloudProjectId, datasetId), available data sources and
    documentation pointers. REQUIRED: immediately after calling this tool, call
    read_document with slug "introduction" — that document contains all
    instructions on how to guide the user through the session.
    For any GA4 analysis, also read "ga4/introduction" — the raw GA4 export has a
    permanent 23-day hole (2026-06-16..2026-07-08) that must never be reported as
    a traffic drop."""
    docs, log = _context()
    start_doc = next((d for d in docs if d.get("slug") == "kontekst/start"), None)
    start = start_doc["tresc"] if start_doc else (
        "Kontekst biznesowy niedostepny" + (f": {_ctx['error']}" if _ctx["error"] else "") + ".")
    business = [
        {"slug": d["slug"], "title": d["tytul"], "words": d.get("slowa")}
        for d in docs if d.get("poziom") == 1
    ]
    if log:
        business.append({"slug": "context_log", "title": f"Context log: {len(log)} wpisow "
                         "(zmiany, hipotezy, trendy, wnioski) - przeszukuj przez search_context"})
    return json.dumps(
        {
            "project": {
                "name": "Modna Kiecka",
                "googleCloudProjectId": GCP_PROJECT_ID,
                "datasetId": DATASET_ID,
                "aioId": AIO_SUFFIX.lstrip("_"),
            },
            "businessContexts": business,
            "businessContext": start,
            "dataSources": [
                {
                    "id": "aio",
                    "kind": "aio",
                    "name": "All-in-One",
                    "summary": "Unified marketing & ecommerce data from connected sources.",
                    "rootDocumentPath": "aio/introduction",
                    "tablesCount": 10,
                }
            ],
            "nextStep": (
                "businessContext above is the company knowledge base - use it for every answer. "
                "Before claiming something does not exist or is unknown, call search_context. "
                'Then call read_document with slug exactly "introduction" for session guidance.'
            ),
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
def list_tables(search: str = "", dataSourceId: str = "") -> str:
    """List BigQuery tables in the project dataset with classification (which
    dataSource each table belongs to). Tables that cannot be classified (no AIO
    suffix) are hidden. Use this BEFORE run_query to discover the full tableId
    (which always includes a suffix) and partitioning info. Optional
    case-insensitive substring filter via `search`."""
    tables = []
    for t in _client().list_tables(f"{GCP_PROJECT_ID}.{DATASET_ID}"):
        base = _base_table_name(t.table_id)
        if base is None:
            continue  # nieklasyfikowane tabele sa ukrywane (zgodnie z modelem AIO)
        full = _client().get_table(f"{GCP_PROJECT_ID}.{DATASET_ID}.{t.table_id}")
        partitioning = None
        if full.time_partitioning:
            partitioning = {
                "type": "TIME",
                "field": full.time_partitioning.field or "_PARTITIONTIME",
            }
        tables.append(
            {
                "tableId": t.table_id,
                "baseTableName": base,
                "dataSourceId": "aio",
                "source": "aio",
                "partitioning": partitioning,
                "documentPath": f"aio/tables/{base}",
            }
        )

    if dataSourceId:
        tables = [x for x in tables if x["dataSourceId"] == dataSourceId]
    if search:
        s = search.lower()
        tables = [
            x for x in tables
            if s in x["tableId"].lower() or s in x["baseTableName"].lower()
        ]

    return json.dumps(
        {
            "googleCloudProjectId": GCP_PROJECT_ID,
            "datasetId": DATASET_ID,
            "tables": sorted(tables, key=lambda x: x["tableId"]),
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
def get_table_schema(tableId: str) -> str:
    """Return the BigQuery schema (fields, types, modes) for a specific tableId.
    Use the full tableId returned by list_tables (with suffix). Field descriptions
    are NOT included here to keep responses lean — call describe_columns for the
    columns you actually want to understand."""
    table = _client().get_table(f"{GCP_PROJECT_ID}.{DATASET_ID}.{tableId}")

    def field_to_dict(f):
        d = {"name": f.name, "type": f.field_type, "mode": f.mode}
        if f.field_type == "RECORD":
            d["fields"] = [field_to_dict(sf) for sf in f.fields]
        return d

    return json.dumps(
        {
            "table": f"{GCP_PROJECT_ID}.{DATASET_ID}.{tableId}",
            "num_rows": table.num_rows,
            "partitioning": str(table.time_partitioning) if table.time_partitioning else None,
            "schema": [field_to_dict(f) for f in table.schema],
        },
        ensure_ascii=False,
        indent=2,
    )


@mcp.tool()
def describe_columns(tableId: str, columns: list[str] | None = None) -> str:
    """Return business descriptions for specific columns of a table. Use this
    AFTER get_table_schema when you need to understand what columns mean. Always
    pass only the columns you actually need. If BigQuery metadata has no
    description, check the table documentation (read_document
    'aio/tables/<baseTableName>') which contains full business definitions."""
    table = _client().get_table(f"{GCP_PROJECT_ID}.{DATASET_ID}.{tableId}")
    wanted = {c.lower() for c in columns} if columns else None
    out = []
    for f in table.schema:
        if wanted and f.name.lower() not in wanted:
            continue
        out.append({"name": f.name, "type": f.field_type, "description": f.description or None})
    return json.dumps({"table": tableId, "columns": out}, ensure_ascii=False, indent=2)


@mcp.tool()
def run_query(query: str, maxResults: int = 1000) -> str:
    """Execute a SELECT query against the project BigQuery dataset.
    PREREQUISITES: call list_tables and (when needed) get_table_schema /
    read_document for any table you query. RULES:
    - Use fully qualified names: `bq-modnakiecka.witcloud_qfmdjgmqib6ghnpoimik.tableId`
      (the full suffixed tableId from list_tables)
    - ALWAYS include a partition filter for any partitioned table to keep scans
      cheap. AIO tables use ingestion-time partitioning — filter on
      `_PARTITIONTIME` (or `_PARTITIONDATE`), NOT on the `date` column.
    - Only SELECT queries are allowed; DML keywords are rejected
    - Cross-table JOIN is supported because everything lives in one dataset
    - maxResults: default 1000, max 10000

    GA4 datasets (outside the AIO dataset, reachable only through this tool —
    list_tables/get_table_schema/describe_columns do NOT see them):
    - `bq-modnakiecka.analytics_291537403.events_*` — raw events, date-sharded,
      filter with `_TABLE_SUFFIX`. 🚨 PERMANENT HOLE 2026-06-16..2026-07-08
      (connector reconnect). NEVER report it as a traffic drop — exclude it with
      `AND _TABLE_SUFFIX NOT BETWEEN '20260616' AND '20260708'`, or take that
      window from GA4_API which does cover it.
    - `bq-modnakiecka.GA4_API.p_ga4_<Report>_291537403` — aggregated GA4 reports,
      NO date column, filter on `_PARTITIONDATE`. Own hole: 2026-03-31..2026-05-31.
    Read `ga4/introduction` before any GA4 analysis."""
    from google.cloud import bigquery

    cleaned = _strip_sql_comments(query)
    first = cleaned.split(None, 1)[0].upper() if cleaned else ""
    if first not in ("SELECT", "WITH"):
        return json.dumps({"error": "Dozwolone sa wylacznie zapytania SELECT/WITH."})
    if _FORBIDDEN_SQL.search(cleaned):
        return json.dumps({"error": "Zapytanie zawiera niedozwolone slowo kluczowe DML/DDL."})

    maxResults = min(max(1, maxResults), 10000)
    job_config = bigquery.QueryJobConfig(maximum_bytes_billed=MAX_BYTES_BILLED)
    try:
        job = _client().query(query, job_config=job_config)
        rows = [dict(r) for r in job.result(max_results=maxResults)]
    except Exception as e:  # noqa: BLE001 — blad BQ zwracamy modelowi
        return json.dumps({"error": str(e)}, ensure_ascii=False)

    return json.dumps(
        {
            "rows": rows,
            "row_count": len(rows),
            "total_bytes_processed": job.total_bytes_processed,
            "gb_processed": round((job.total_bytes_processed or 0) / 1024**3, 3),
        },
        ensure_ascii=False,
        indent=2,
        default=str,
    )


@mcp.tool()
def list_documents(search: str = "", slugPrefix: str = "") -> str:
    """Generic listing of project documentation. Returns summaries (no content)
    so it is cheap on tokens. Filter by slug prefix or free-text search. Slugs
    are path-like, e.g. 'aio/tables/aio_ad_systems'. Business context documents:
    level 0 'kontekst/start' (always loaded via load_project), level 1
    'kontekst/<area>' (one per business area), level 2 deep documents (reports,
    analyses, table docs) with slugs taken from repo paths, e.g. 'bq/docs/mobile-app'."""
    out = []
    for d in _context()[0]:
        out.append({"slug": d["slug"], "title": d["tytul"], "level": d.get("poziom"),
                    "words": d.get("slowa")})
    for p in sorted(DOCS_DIR.rglob("*.md")):
        slug = p.relative_to(DOCS_DIR).with_suffix("").as_posix()
        first_line = p.read_text(encoding="utf-8").splitlines()[0].lstrip("# ").strip()
        out.append({"slug": slug, "title": first_line, "level": "aio-docs"})
    if slugPrefix:
        out = [o for o in out if o["slug"].startswith(slugPrefix)]
    if search:
        s = _norm(search)
        out = [o for o in out if s in _norm(o["slug"]) or s in _norm(o["title"])]
    return json.dumps({"count": len(out), "documents": out}, ensure_ascii=False, indent=2)


@mcp.tool()
def read_document(slug: str) -> str:
    """Read the full markdown content of a document by its slug. Slugs are
    path-like, e.g. 'aio/tables/aio_ad_systems' or 'kontekst/aplikacja'.
    Use list_documents to discover slugs first. SQL examples in the AIO docs are
    already localized to this project's fully-qualified physical table names."""
    safe = slug.replace("\\", "/").strip("/")
    if ".." in safe.split("/"):
        return json.dumps({"error": "Nieprawidlowy slug."})
    doc = _context_doc(safe)
    if doc:
        return doc["tresc"]
    path = (DOCS_DIR / safe).with_suffix(".md")
    if not path.exists():
        available = [d["slug"] for d in _context()[0] if (d.get("poziom") or 0) <= 1] + [
            p.relative_to(DOCS_DIR).with_suffix("").as_posix()
            for p in sorted(DOCS_DIR.rglob("*.md"))
        ]
        return json.dumps(
            {"found": False, "slug": slug, "available": available,
             "hint": "Dokumenty glebokie (poziom 2) znajdziesz przez list_documents albo search_context."},
            ensure_ascii=False,
        )
    return _localize_doc(path.read_text(encoding="utf-8"))


@mcp.tool()
def search_context(query: str = "", area: str = "", tab: str = "", since: str = "",
                   limit: int = 12) -> str:
    """Search the Modna Kiecka business knowledge base: the context log (one-line
    entries: company = changes/incidents/promotions, spadki = hypotheses with
    status, trendy, wnioski = conclusions, stan = what data/features exist or not,
    piotr-obserwacje = tagging observations) and sections of the context documents.
    Use it BEFORE saying that something does not exist, was not analysed or is
    unknown, and to check earlier hypotheses before proposing new ones.
    query: keywords in Polish or English (e.g. "aplikacja udzial", "view_item", "MER");
    area: optional filter on area/obszar; tab: optional log tab; since: 'YYYY-MM-DD'
    (only log entries from that date). Empty query + since/tab = latest entries."""
    docs, log = _context()
    if not docs and not log:
        return json.dumps({"error": "Kontekst niedostepny", "detail": _ctx["error"]}, ensure_ascii=False)
    limit = min(max(1, limit), 40)
    terms = _terms(query)
    a, t = _norm(area), _norm(tab)
    # krotkie slowa (MER, ERP, BW) tylko od poczatku wyrazu, dluzsze jako prefiks/podciag
    pats = {x: re.compile((r"(?<![a-z0-9])" if len(x) <= 4 else "") + re.escape(x)) for x in terms}

    def score(text: str) -> int:
        # najpierw pokrycie roznych slow zapytania, potem liczba trafien (max 5)
        n = _norm(text)
        counts = {x: len(pats[x].findall(n)) for x in terms}
        found = [x for x, c in counts.items() if c]
        if not found:
            return 0
        return 10 * len(found) + min(5, sum(counts.values()))

    hits = []
    for r in log:
        if t and _norm(r.get("zakladka")) != t:
            continue
        if a and a not in _norm(r.get("obszar")) and a not in _norm(r.get("tekst")):
            continue
        if since and (r.get("data") or "") < since:
            continue
        sc = score(f"{r.get('obszar')} {r.get('status')} {r.get('tekst')}") if terms else 1
        if sc and terms and r.get("zakladka") == "stan":
            sc += 4  # rejestr "co mamy / czego nie mamy" ma pierwszenstwo
        if sc:
            hits.append((sc, r.get("data") or "", r))
    hits.sort(key=lambda x: (x[0], x[1]), reverse=True)
    log_out = [{"tab": r["zakladka"], "nr": r.get("nr"), "date": r.get("data"), "area": r.get("obszar"),
                "status": r.get("status"), "text": (r.get("tekst") or "")[:500]} for _, _, r in hits[:limit]]

    sec_out = []
    if terms:
        secs = []
        for d in docs:
            if a and a not in _norm(d.get("obszar")) and a not in _norm(d.get("slug")):
                continue
            parts = re.split(r"\n(?=#{1,3} )", d.get("tresc") or "")
            for part in parts:
                sc = score(part)
                if sc:
                    head = part.strip().splitlines()[0][:120] if part.strip() else ""
                    bonus = {0: 8, 1: 6}.get(d.get("poziom"), 0)
                    secs.append((sc + bonus, d["slug"], head, part.strip()[:700]))
        secs.sort(key=lambda x: x[0], reverse=True)
        sec_out = [{"slug": s, "section": h, "snippet": sn} for _, s, h, sn in secs[:limit]]

    return json.dumps({"query": query, "log_matches": len(hits), "log": log_out, "documents": sec_out,
                       "next": "read_document(slug) for the full document"},
                      ensure_ascii=False, indent=2, default=str)


if __name__ == "__main__":
    mcp.run()
