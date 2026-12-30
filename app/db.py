import sqlite3
from pathlib import Path
from unicodedata import normalize

SCHEMA_VERSION = 8

_COLUMN_ADDITIONS = {
    "projects": {
        "name_key": "TEXT NOT NULL DEFAULT ''",
        "status": "TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived'))",
    },
    "participants": {
        "name_key": "TEXT NOT NULL DEFAULT ''",
        "is_calculation_lead": "INTEGER NOT NULL DEFAULT 0 CHECK (is_calculation_lead IN (0, 1))",
    },
    "works": {
        "calculation_lead_id": "INTEGER REFERENCES participants(id) ON DELETE RESTRICT",
        "notes": "TEXT NOT NULL DEFAULT ''",
        "deduction_basis_points": "INTEGER NOT NULL DEFAULT 0 CHECK (deduction_basis_points BETWEEN 0 AND 9999)",
        "deduction_cents": "INTEGER NOT NULL DEFAULT 0 CHECK (deduction_cents >= 0)",
        "distribution_mode": "TEXT NOT NULL DEFAULT 'manual' CHECK (distribution_mode IN ('manual', 'equal'))",
        "voided_at": "TEXT",
        "void_reason": "TEXT NOT NULL DEFAULT ''",
    },
    "accruals": {
        "calculated_amount_cents": "INTEGER NOT NULL DEFAULT 1 CHECK (calculated_amount_cents > 0)",
    },
}


def connect(database_path: Path) -> sqlite3.Connection:
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database_path, timeout=10, check_same_thread=False)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    return connection


def initialize(database_path: Path) -> None:
    with connect(database_path) as connection:
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise RuntimeError(
                "Версия базы данных новее поддерживаемой версией приложения."
            )
        if version == SCHEMA_VERSION:
            return
        if version > 0:
            _migrate_existing_schema(connection, version)
            return

        connection.executescript(
            """
            BEGIN IMMEDIATE;
            CREATE TABLE projects (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                name_key TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active'
                    CHECK (status IN ('active', 'archived')),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE participants (
                id INTEGER PRIMARY KEY,
                name TEXT NOT NULL,
                name_key TEXT NOT NULL,
                is_calculation_lead INTEGER NOT NULL DEFAULT 0
                    CHECK (is_calculation_lead IN (0, 1)),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE works (
                id INTEGER PRIMARY KEY,
                project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE RESTRICT,
                calculation_lead_id INTEGER REFERENCES participants(id) ON DELETE RESTRICT,
                title TEXT NOT NULL,
                reference TEXT NOT NULL DEFAULT '',
                notes TEXT NOT NULL DEFAULT '',
                work_date TEXT NOT NULL,
                amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
                deduction_basis_points INTEGER NOT NULL DEFAULT 0
                    CHECK (deduction_basis_points BETWEEN 0 AND 9999),
                deduction_cents INTEGER NOT NULL DEFAULT 0 CHECK (deduction_cents >= 0),
                distribution_mode TEXT NOT NULL DEFAULT 'manual'
                    CHECK (distribution_mode IN ('manual', 'equal')),
                voided_at TEXT,
                void_reason TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE receipts (
                id INTEGER PRIMARY KEY,
                work_id INTEGER NOT NULL REFERENCES works(id) ON DELETE RESTRICT,
                receipt_date TEXT NOT NULL,
                amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
                reference TEXT NOT NULL DEFAULT '',
                voided_at TEXT,
                void_reason TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE accruals (
                id INTEGER PRIMARY KEY,
                work_id INTEGER NOT NULL REFERENCES works(id) ON DELETE RESTRICT,
                participant_id INTEGER NOT NULL REFERENCES participants(id) ON DELETE RESTRICT,
                amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
                calculated_amount_cents INTEGER NOT NULL CHECK (calculated_amount_cents > 0),
                UNIQUE (work_id, participant_id)
            );

            CREATE TABLE payout_operations (
                id INTEGER PRIMARY KEY,
                operation_date TEXT NOT NULL,
                reference TEXT NOT NULL DEFAULT '',
                voided_at TEXT,
                void_reason TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE payout_allocations (
                id INTEGER PRIMARY KEY,
                operation_id INTEGER NOT NULL REFERENCES payout_operations(id) ON DELETE RESTRICT,
                accrual_id INTEGER NOT NULL REFERENCES accruals(id) ON DELETE RESTRICT,
                amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
                UNIQUE (operation_id, accrual_id)
            );

            CREATE TABLE receipt_allocations (
                receipt_id INTEGER PRIMARY KEY REFERENCES receipts(id) ON DELETE RESTRICT,
                accrual_id INTEGER NOT NULL REFERENCES accruals(id) ON DELETE RESTRICT,
                amount_cents INTEGER NOT NULL CHECK (amount_cents > 0)
            );

            CREATE TABLE accrual_reallocations (
                id INTEGER PRIMARY KEY,
                operation_id INTEGER NOT NULL REFERENCES payout_operations(id) ON DELETE RESTRICT,
                source_accrual_id INTEGER NOT NULL REFERENCES accruals(id) ON DELETE RESTRICT,
                target_accrual_id INTEGER NOT NULL REFERENCES accruals(id) ON DELETE RESTRICT,
                amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
                CHECK (source_accrual_id <> target_accrual_id),
                UNIQUE (operation_id, target_accrual_id)
            );

            CREATE INDEX works_project_date_idx ON works(project_id, work_date);
            CREATE INDEX receipts_date_idx ON receipts(receipt_date);
            CREATE INDEX payout_operations_date_idx ON payout_operations(operation_date);
            CREATE INDEX accruals_work_idx ON accruals(work_id);
            CREATE INDEX payout_allocations_accrual_idx ON payout_allocations(accrual_id);
            CREATE UNIQUE INDEX participants_single_calculation_lead_idx
                ON participants(is_calculation_lead) WHERE is_calculation_lead = 1;
            CREATE INDEX receipt_allocations_accrual_idx ON receipt_allocations(accrual_id);
            CREATE INDEX accrual_reallocations_source_idx ON accrual_reallocations(source_accrual_id);
            CREATE INDEX accrual_reallocations_target_idx ON accrual_reallocations(target_accrual_id);

            PRAGMA user_version = 8;
            COMMIT;
            """
        )


def _migrate_existing_schema(
    connection: sqlite3.Connection, current_version: int
) -> None:
    connection.execute("BEGIN IMMEDIATE")
    try:
        missing_name_keys: list[str] = []
        calculation_lead_added = False
        for table_name, columns in _COLUMN_ADDITIONS.items():
            existing_columns = {
                row["name"]
                for row in connection.execute(f"PRAGMA table_info({table_name})")
            }
            if not existing_columns:
                raise RuntimeError(
                    "В базе данных отсутствует таблица, необходимая для обновления."
                )
            for column_name, definition in columns.items():
                if column_name not in existing_columns:
                    connection.execute(
                        f"ALTER TABLE {table_name} ADD COLUMN {column_name} {definition}"
                    )
                    if column_name == "calculation_lead_id":
                        calculation_lead_added = True
                    if column_name == "name_key":
                        missing_name_keys.append(table_name)

        for table_name in missing_name_keys:
            rows = connection.execute(f"SELECT id, name FROM {table_name}").fetchall()
            for row in rows:
                name_key = normalize("NFKC", row["name"]).casefold()
                connection.execute(
                    f"UPDATE {table_name} SET name_key = ? WHERE id = ?",
                    (name_key, row["id"]),
                )

        connection.execute(
            """CREATE TABLE IF NOT EXISTS receipt_allocations (
                receipt_id INTEGER PRIMARY KEY REFERENCES receipts(id) ON DELETE RESTRICT,
                accrual_id INTEGER NOT NULL REFERENCES accruals(id) ON DELETE RESTRICT,
                amount_cents INTEGER NOT NULL CHECK (amount_cents > 0)
            )"""
        )
        connection.execute(
            """CREATE TABLE IF NOT EXISTS accrual_reallocations (
                id INTEGER PRIMARY KEY,
                operation_id INTEGER NOT NULL REFERENCES payout_operations(id) ON DELETE RESTRICT,
                source_accrual_id INTEGER NOT NULL REFERENCES accruals(id) ON DELETE RESTRICT,
                target_accrual_id INTEGER NOT NULL REFERENCES accruals(id) ON DELETE RESTRICT,
                amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
                CHECK (source_accrual_id <> target_accrual_id),
                UNIQUE (operation_id, target_accrual_id)
            )"""
        )
        connection.execute(
            """CREATE INDEX IF NOT EXISTS receipt_allocations_accrual_idx
               ON receipt_allocations(accrual_id)"""
        )
        connection.execute(
            """CREATE UNIQUE INDEX IF NOT EXISTS participants_single_calculation_lead_idx
               ON participants(is_calculation_lead) WHERE is_calculation_lead = 1"""
        )
        connection.execute(
            """CREATE INDEX IF NOT EXISTS accrual_reallocations_source_idx
               ON accrual_reallocations(source_accrual_id)"""
        )
        connection.execute(
            """CREATE INDEX IF NOT EXISTS accrual_reallocations_target_idx
               ON accrual_reallocations(target_accrual_id)"""
        )

        if calculation_lead_added:
            leads = connection.execute(
                "SELECT id FROM participants WHERE is_calculation_lead = 1"
            ).fetchall()
            if len(leads) == 1:
                connection.execute(
                    """UPDATE works SET calculation_lead_id = ?
                       WHERE calculation_lead_id IS NULL
                         AND NOT EXISTS (
                             SELECT 1 FROM receipts WHERE receipts.work_id = works.id
                         )
                         AND NOT EXISTS (
                             SELECT 1 FROM accruals
                             JOIN payout_allocations ON payout_allocations.accrual_id = accruals.id
                             WHERE accruals.work_id = works.id
                         )""",
                    (leads[0]["id"],),
                )

        if current_version < 5:
            leads = connection.execute(
                "SELECT id FROM participants WHERE is_calculation_lead = 1"
            ).fetchall()
            participants = connection.execute(
                "SELECT id FROM participants ORDER BY id"
            ).fetchall()
            if len(leads) == 1 and len(participants) == 3:
                from app.logic import rebuild_receipt_allocations

                lead_id = leads[0]["id"]
                legacy_works = connection.execute(
                    """SELECT id, amount_cents, deduction_cents FROM works
                       WHERE calculation_lead_id IS NULL AND distribution_mode = 'equal'"""
                ).fetchall()
                for work in legacy_works:
                    distributable_cents = work["amount_cents"] - work["deduction_cents"]
                    if distributable_cents < 0 or distributable_cents % 100:
                        continue
                    common_share, remainder = divmod(distributable_cents // 100, 3)
                    expected = {
                        participant["id"]: (
                            common_share
                            + (remainder if participant["id"] == lead_id else 0)
                        )
                        * 100
                        for participant in participants
                    }
                    accrual_rows = connection.execute(
                        "SELECT participant_id, amount_cents FROM accruals WHERE work_id = ?",
                        (work["id"],),
                    ).fetchall()
                    actual = {
                        row["participant_id"]: row["amount_cents"]
                        for row in accrual_rows
                    }
                    if len(accrual_rows) != 3 or actual != expected:
                        continue
                    connection.execute(
                        "UPDATE works SET calculation_lead_id = ? WHERE id = ?",
                        (lead_id, work["id"]),
                    )
                    rebuild_receipt_allocations(connection, work["id"])

        if current_version < 7:
            works = connection.execute(
                """SELECT id, amount_cents, deduction_cents, distribution_mode,
                          calculation_lead_id
                   FROM works"""
            ).fetchall()
            for work in works:
                allocations = connection.execute(
                    """SELECT id, participant_id, amount_cents FROM accruals
                       WHERE work_id = ? ORDER BY participant_id""",
                    (work["id"],),
                ).fetchall()
                calculated_amounts = {
                    row["id"]: row["amount_cents"] for row in allocations
                }
                distributable_cents = work["amount_cents"] - work["deduction_cents"]
                if (
                    work["distribution_mode"] == "equal"
                    and work["calculation_lead_id"] is not None
                    and len(allocations) == 3
                    and distributable_cents >= 300
                    and distributable_cents % 100 == 0
                    and work["calculation_lead_id"]
                    in {row["participant_id"] for row in allocations}
                ):
                    share_rubles, remainder_rubles = divmod(
                        distributable_cents // 100, 3
                    )
                    calculated_amounts = {
                        row["id"]: (
                            share_rubles
                            + (
                                remainder_rubles
                                if row["participant_id"] == work["calculation_lead_id"]
                                else 0
                            )
                        )
                        * 100
                        for row in allocations
                    }
                connection.executemany(
                    "UPDATE accruals SET calculated_amount_cents = ? WHERE id = ?",
                    [
                        (amount_cents, accrual_id)
                        for accrual_id, amount_cents in calculated_amounts.items()
                    ],
                )

        connection.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        connection.commit()
    except sqlite3.Error:
        connection.rollback()
        raise
