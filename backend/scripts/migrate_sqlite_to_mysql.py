from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import MetaData, create_engine, func, select, text
from sqlalchemy.sql.sqltypes import JSON, Boolean, DateTime, Integer, Numeric

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.core.crypto import decrypt_str  # noqa: E402

SKIP_TABLES = {"alembic_version", "sqlite_sequence"}


def _coerce_value(val: Any, col_type: Any) -> Any:
    if val is None:
        return None
    if isinstance(col_type, JSON):
        if isinstance(val, str):
            stripped = val.strip()
            if not stripped:
                return None
            try:
                return json.loads(stripped)
            except json.JSONDecodeError:
                return val
        return val
    if isinstance(col_type, Boolean):
        if isinstance(val, bool):
            return val
        if isinstance(val, (int, float)):
            return bool(val)
        return str(val).strip().lower() in ("1", "true", "yes", "on")
    if isinstance(col_type, DateTime):
        if isinstance(val, datetime):
            if val.tzinfo is not None:
                return val.astimezone(timezone.utc).replace(tzinfo=None)
            return val
        s = str(val).strip()
        if not s:
            return None
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return dt
    if isinstance(col_type, Numeric):
        return Decimal(str(val))
    return val


def _run_alembic_upgrade(mysql_url: str) -> None:
    env = os.environ.copy()
    env["DATABASE_URL"] = mysql_url
    cmd = [sys.executable, "-m", "alembic", "upgrade", "head"]
    print(f"[migrate] Running Alembic upgrade head against target MySQL...")
    subprocess.run(cmd, cwd=str(BACKEND_ROOT), env=env, check=True)


def migrate_sqlite_to_mysql(
    *,
    sqlite_path: Path,
    mysql_url: str,
    dry_run: bool = False,
    truncate_target: bool = False,
    skip_alembic: bool = False,
    batch_size: int = 500,
) -> None:
    if not sqlite_path.exists():
        raise FileNotFoundError(f"SQLite file not found: {sqlite_path}")
    if not mysql_url.startswith("mysql"):
        raise ValueError(f"Target URL must be a MySQL URL, got: {mysql_url}")

    if not skip_alembic and not dry_run:
        _run_alembic_upgrade(mysql_url)

    src_engine = create_engine(f"sqlite:///{sqlite_path.resolve()}", future=True)
    dst_engine = create_engine(mysql_url, pool_pre_ping=True, future=True)

    src_meta = MetaData()
    src_meta.reflect(bind=src_engine)
    dst_meta = MetaData()
    dst_meta.reflect(bind=dst_engine)

    tables_to_copy = [
        t for t in src_meta.sorted_tables if t.name not in SKIP_TABLES
    ]
    missing_tables = [t.name for t in tables_to_copy if t.name not in dst_meta.tables]
    if missing_tables:
        raise RuntimeError(
            f"Target MySQL is missing tables (run alembic upgrade head first): {missing_tables}"
        )

    for src_tbl in tables_to_copy:
        dst_tbl = dst_meta.tables[src_tbl.name]
        missing_cols = [c.name for c in src_tbl.columns if c.name not in dst_tbl.c]
        if missing_cols:
            raise RuntimeError(
                f"Target MySQL table '{src_tbl.name}' missing columns: {missing_cols}"
            )

    if dry_run:
        print("[dry-run] Schema compatibility OK. Source row counts:")
        with src_engine.connect() as s_conn:
            for src_tbl in tables_to_copy:
                cnt = s_conn.execute(select(func.count()).select_from(src_tbl)).scalar_one()
                print(f"  - {src_tbl.name}: {cnt} rows")
        return

    with src_engine.connect() as s_conn, dst_engine.connect() as d_conn:
        if not truncate_target:
            non_empty = []
            for src_tbl in tables_to_copy:
                dst_tbl = dst_meta.tables[src_tbl.name]
                cnt = int(d_conn.execute(select(func.count()).select_from(dst_tbl)).scalar_one() or 0)
                if cnt > 0:
                    non_empty.append(f"{src_tbl.name}({cnt})")
            if non_empty:
                raise RuntimeError(
                    "Target MySQL already has data in tables: "
                    + ", ".join(non_empty)
                    + ". Pass --truncate-target to replace target data cleanly."
                )

        d_conn.execute(text("SET FOREIGN_KEY_CHECKS = 0"))
        d_conn.commit()
        try:
            if truncate_target:
                print("[migrate] Truncating target MySQL tables...")
                for src_tbl in reversed(tables_to_copy):
                    d_conn.execute(text(f"TRUNCATE TABLE `{src_tbl.name}`"))
                d_conn.commit()

            for src_tbl in tables_to_copy:
                dst_tbl = dst_meta.tables[src_tbl.name]
                col_names = [c.name for c in src_tbl.columns]
                rows = s_conn.execute(select(src_tbl)).mappings().all()
                if not rows:
                    print(f"  [copy] {src_tbl.name}: 0 rows")
                    continue

                batch: list[dict[str, Any]] = []
                for row in rows:
                    payload = {
                        cname: _coerce_value(row[cname], dst_tbl.c[cname].type)
                        for cname in col_names
                    }
                    batch.append(payload)
                    if len(batch) >= batch_size:
                        d_conn.execute(dst_tbl.insert(), batch)
                        batch.clear()
                if batch:
                    d_conn.execute(dst_tbl.insert(), batch)
                d_conn.commit()

                # Reset AUTO_INCREMENT if table has integer id PK
                if "id" in dst_tbl.c and isinstance(dst_tbl.c["id"].type, Integer):
                    max_id = int(
                        d_conn.execute(select(func.coalesce(func.max(dst_tbl.c["id"]), 0))).scalar_one()
                        or 0
                    )
                    d_conn.execute(
                        text(f"ALTER TABLE `{src_tbl.name}` AUTO_INCREMENT = {max_id + 1}")
                    )
                    d_conn.commit()
                print(f"  [copy] {src_tbl.name}: {len(rows)} rows")
        finally:
            d_conn.execute(text("SET FOREIGN_KEY_CHECKS = 1"))
            d_conn.commit()

    # Post-migration strict verification
    print("[verify] Checking row counts, PK bounds, and Fernet secret decryption...")
    mismatches: list[str] = []
    with src_engine.connect() as s_conn, dst_engine.connect() as d_conn:
        for src_tbl in tables_to_copy:
            dst_tbl = dst_meta.tables[src_tbl.name]
            s_cnt = int(s_conn.execute(select(func.count()).select_from(src_tbl)).scalar_one() or 0)
            d_cnt = int(d_conn.execute(select(func.count()).select_from(dst_tbl)).scalar_one() or 0)
            if s_cnt != d_cnt:
                mismatches.append(f"{src_tbl.name}: count src={s_cnt} != dst={d_cnt}")
                continue
            if "id" in dst_tbl.c and s_cnt > 0:
                s_max = s_conn.execute(select(func.max(src_tbl.c["id"]))).scalar_one()
                d_max = d_conn.execute(select(func.max(dst_tbl.c["id"]))).scalar_one()
                if s_max != d_max:
                    mismatches.append(f"{src_tbl.name}: max(id) src={s_max} != dst={d_max}")

        # Verify Fernet decryption on migrated encrypted columns
        decrypt_checks = [
            ("kuaishou_oauth_accounts", "encrypted_access_token"),
            ("credential_pool_items", "encrypted_payload"),
            ("external_credentials", "encrypted_payload"),
            ("feishu_webhooks", "webhook_url_encrypted"),
        ]
        for tbl_name, col_name in decrypt_checks:
            if tbl_name not in dst_meta.tables:
                continue
            tbl = dst_meta.tables[tbl_name]
            if col_name not in tbl.c:
                continue
            vals = d_conn.execute(
                select(tbl.c[col_name]).where(tbl.c[col_name].is_not(None))
            ).scalars().all()
            dec_ok = 0
            for raw_val in vals:
                if raw_val:
                    dec = decrypt_str(str(raw_val))
                    if str(raw_val).strip() and dec == "" and len(str(raw_val)) > 10:
                        mismatches.append(f"{tbl_name}.{col_name}: Fernet decryption returned empty")
                        break
                    dec_ok += 1
            print(f"  [decrypt] {tbl_name}.{col_name}: {dec_ok} values verified OK")

    if mismatches:
        raise RuntimeError("Migration verification FAILED:\n  - " + "\n  - ".join(mismatches))

    print(f"[done] Lossless migration & verification PASSED across {len(tables_to_copy)} tables.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Lossless SQLite to MySQL data migrator")
    parser.add_argument(
        "--sqlite-path",
        default="data/app.db",
        help="Path to source SQLite DB (default: data/app.db)",
    )
    parser.add_argument(
        "--mysql-url",
        default=os.getenv("DATABASE_URL", ""),
        help="Target SQLAlchemy MySQL URL (default: $DATABASE_URL)",
    )
    parser.add_argument("--dry-run", action="store_true", help="Inspect schema and counts only")
    parser.add_argument(
        "--truncate-target",
        action="store_true",
        help="Truncate target MySQL tables before inserting",
    )
    parser.add_argument(
        "--skip-alembic",
        action="store_true",
        help="Skip running alembic upgrade head before copying data",
    )
    parser.add_argument("--batch-size", type=int, default=500, help="Insert batch size")
    args = parser.parse_args()

    migrate_sqlite_to_mysql(
        sqlite_path=(BACKEND_ROOT / args.sqlite_path)
        if not Path(args.sqlite_path).is_absolute()
        else Path(args.sqlite_path),
        mysql_url=args.mysql_url,
        dry_run=args.dry_run,
        truncate_target=args.truncate_target,
        skip_alembic=args.skip_alembic,
        batch_size=args.batch_size,
    )


if __name__ == "__main__":
    main()
