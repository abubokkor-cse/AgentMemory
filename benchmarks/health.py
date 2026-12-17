"""Run with uv run python benchmarks/health.py. Uses only synthetic temporary data."""

import argparse
import json
import sqlite3
import tracemalloc
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

from agentmemory.dashboard.data import Dashboard
from agentmemory.health.analyzer import analyze
from agentmemory.storage import initialize_storage

MULTILINGUAL_RECORDS = (
    (
        1,
        "Cache session tokens locally",
        "Store session tokens in SQLite cache with strict expiration policy for café workers",
    ),
    (
        2,
        "Cache session tokens locally",
        "Store session tokens in SQLite cache with strict expiration policy for café clients",
    ),
    (
        3,
        "Retry webhook delivery failures",
        "Apply exponential backoff when webhook delivery fails for résumé uploads",
    ),
    (
        4,
        "Retry webhook delivery failures",
        "Apply exponential backoff when webhook delivery fails for résumé imports",
    ),
    (
        5,
        "Önbellek geçersizleştirme stratejisi",
        "Oturum açma sonrası önbellek anahtarları çağrı başına güvenli biçimde temizlenir",
    ),
    (
        6,
        "Önbellek geçersizleştirme stratejisi",
        "Oturum açma sonrası önbellek anahtarları istek başına güvenli biçimde temizlenir",
    ),
    (
        7,
        "Günlük yedekleme doğrulama süreci",
        "Veritabanı yedekleri şifreli disk üzerinde düzenli bütünlük kontrolüyle saklanır",
    ),
    (
        8,
        "Günlük yedekleme doğrulama süreci",
        "Veritabanı yedekleri şifreli ortam üzerinde düzenli bütünlük kontrolüyle saklanır",
    ),
    (
        9,
        "Graph layout zoom controls",
        "Use keyboard shortcuts to reset zoom level and focus nodes in the architecture view",
    ),
    (
        10,
        "Bölgesel saat dilimi biçimi",
        "Kullanıcı arayüzü zaman damgalarını yerel takvim ayarlarına göre gösterir",
    ),
    (
        11,
        "Rotate signing keys quarterly",
        "Generate fresh signing keys every quarter and archive expired public metadata",
    ),
    (
        12,
        "İmza anahtarlarını üç ayda bir yenile",
        "Her çeyrekte yeni imza anahtarları üret ve süresi dolan açık üstveriyi arşivle",
    ),
)

EXPECTED_MULTILINGUAL_PAIRS = (
    ("1", "2"),
    ("3", "4"),
    ("5", "6"),
    ("7", "8"),
)


def rows(size):
    for index in range(size):
        key = index - 1 if index % 20 == 1 else index
        yield "sample", f"Decision service{key} route{key}", (
            f"Store event{key} in table{key} with policy{key} for tenant{key % 100} revision{index}")


def measure(size):
    with TemporaryDirectory() as directory:
        path = Path(directory) / "health.db"
        with closing(sqlite3.connect(path)) as db, db:
            initialize_storage(db)
            db.executemany("INSERT INTO decisions(project_id,title,body) VALUES (?,?,?)", rows(size))
        tracemalloc.start()
        start = perf_counter()
        report = analyze(Dashboard(path.parent, "sample", path))
        elapsed = perf_counter() - start
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        check = next(item for item in report["checks"] if item["code"] == "similarity")
        assert check["complete"] and check["count"] == size // 20
        print(json.dumps(dict(records=size, seconds=round(elapsed, 3), peak_mib=round(peak/2**20, 2),
                              candidates=check["candidates"], matches=check["count"])))


def measure_multilingual():
    expected = {tuple(sorted(pair, key=int)) for pair in EXPECTED_MULTILINGUAL_PAIRS}
    with TemporaryDirectory() as directory:
        path = Path(directory) / "health.db"
        with closing(sqlite3.connect(path)) as db, db:
            initialize_storage(db)
            db.executemany(
                "INSERT INTO decisions(id,project_id,title,body) VALUES (?,'sample',?,?)",
                MULTILINGUAL_RECORDS,
            )
        tracemalloc.start()
        start = perf_counter()
        report = analyze(Dashboard(path.parent, "sample", path))
        elapsed = perf_counter() - start
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
    check = next(item for item in report["checks"] if item["code"] == "similarity")
    observed = {tuple(sorted(pair, key=int)) for pair in check["examples"]}
    sort_key = lambda pair: (int(pair[0]), int(pair[1]))
    missed = [list(pair) for pair in sorted(expected - observed, key=sort_key)]
    unexpected = [list(pair) for pair in sorted(observed - expected, key=sort_key)]
    return dict(
        fixture="multilingual",
        records=len(MULTILINGUAL_RECORDS),
        complete=bool(check["complete"]),
        candidates=check["candidates"],
        expected=len(expected),
        matched=len(expected & observed),
        missed=missed,
        unexpected=unexpected,
        seconds=round(elapsed, 3),
        peak_mib=round(peak / 2**20, 2),
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description="Synthetic Memory Health similarity benchmark.")
    parser.add_argument(
        "--fixture",
        choices=("default", "multilingual"),
        default="default",
        help="Benchmark workload to run (default: synthetic 100/1000/10000 scaling).",
    )
    args = parser.parse_args(argv)
    if args.fixture == "multilingual":
        print(json.dumps(measure_multilingual(), ensure_ascii=False))
        return
    for size in (100, 1000, 10000):
        measure(size)


if __name__ == "__main__":
    main()
