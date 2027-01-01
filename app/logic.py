import sqlite3
from datetime import date


def _filters(
    *,
    date_column: str,
    from_date: date | None,
    to_date: date | None,
    project_id: int | None,
    project_column: str = "w.project_id",
) -> tuple[str, list[object]]:
    clauses: list[str] = []
    values: list[object] = []
    if from_date is not None:
        clauses.append(f"{date_column} >= ?")
        values.append(from_date.isoformat())
    if to_date is not None:
        clauses.append(f"{date_column} <= ?")
        values.append(to_date.isoformat())
    if project_id is not None:
        clauses.append(f"{project_column} = ?")
        values.append(project_id)
    return (" AND " + " AND ".join(clauses)) if clauses else "", values


def dashboard(
    connection: sqlite3.Connection,
    *,
    from_date: date | None,
    to_date: date | None,
    project_id: int | None,
) -> dict[str, object]:
    payment_filter, payment_values = _filters(
        date_column="o.operation_date",
        from_date=from_date,
        to_date=to_date,
        project_id=project_id,
    )
    receipt_filter, receipt_values = _filters(
        date_column="r.receipt_date",
        from_date=from_date,
        to_date=to_date,
        project_id=project_id,
    )

    accrual_totals: dict[int, dict[str, object]] = {}
    accrual_date_from = from_date.isoformat() if from_date is not None else None
    accrual_date_to = to_date.isoformat() if to_date is not None else None
    for row in effective_accruals(connection):
        if row["work_voided_at"] is not None:
            continue
        if project_id is not None and row["project_id"] != project_id:
            continue
        if accrual_date_from is not None and row["work_date"] < accrual_date_from:
            continue
        if accrual_date_to is not None and row["work_date"] > accrual_date_to:
            continue
        participant = accrual_totals.setdefault(
            row["participant_id"],
            {
                "id": row["participant_id"],
                "name": row["participant_name"],
                "accrued_cents": 0,
                "due_cents": 0,
                "payout_available_cents": 0,
            },
        )
        participant["accrued_cents"] += row["amount_cents"]
        participant["due_cents"] += row["amount_cents"] - row["paid_cents"]
        participant["payout_available_cents"] += row["payout_available_cents"]

    payout_rows = connection.execute(
        """
        SELECT a.participant_id AS id, SUM(pa.amount_cents) AS paid_cents
        FROM payout_allocations pa
        JOIN payout_operations o ON o.id = pa.operation_id AND o.voided_at IS NULL
        JOIN accruals a ON a.id = pa.accrual_id
        JOIN works w ON w.id = a.work_id
        WHERE 1 = 1
          AND w.voided_at IS NULL
        """
        + payment_filter
        + " GROUP BY a.participant_id",
        payment_values,
    ).fetchall()
    receipt_payment_rows = connection.execute(
        """
        SELECT a.participant_id AS id, SUM(ra.amount_cents) AS paid_cents
        FROM receipt_allocations ra
        JOIN receipts r ON r.id = ra.receipt_id AND r.voided_at IS NULL
        JOIN accruals a ON a.id = ra.accrual_id
        JOIN works w ON w.id = a.work_id AND w.voided_at IS NULL
        WHERE 1 = 1
        """
        + receipt_filter
        + " GROUP BY a.participant_id",
        receipt_values,
    ).fetchall()
    receipt_row = connection.execute(
        """
        SELECT COALESCE(SUM(r.amount_cents), 0) AS total_cents
        FROM receipts r
        JOIN works w ON w.id = r.work_id
        WHERE r.voided_at IS NULL AND w.voided_at IS NULL
        """
        + receipt_filter,
        receipt_values,
    ).fetchone()

    actual_payouts = {row["id"]: row["paid_cents"] for row in payout_rows}
    period_payments = actual_payouts.copy()
    for row in receipt_payment_rows:
        period_payments[row["id"]] = (
            period_payments.get(row["id"], 0) + row["paid_cents"]
        )
    participant_summaries = [
        {
            "id": row["id"],
            "name": row["name"],
            "accrued_cents": row["accrued_cents"],
            "paid_cents": period_payments.get(row["id"], 0),
            "payout_paid_cents": actual_payouts.get(row["id"], 0),
            "due_cents": row["due_cents"],
            "payout_available_cents": row["payout_available_cents"],
            "status": _status(row["payout_available_cents"], row["accrued_cents"]),
        }
        for row in sorted(
            accrual_totals.values(), key=lambda item: item["name"].casefold()
        )
    ]

    totals = {
        "received_cents": receipt_row["total_cents"],
        "accrued_cents": sum(row["accrued_cents"] for row in accrual_totals.values()),
        "paid_cents": sum(period_payments.values()),
        "due_cents": sum(row["due_cents"] for row in accrual_totals.values()),
        "payout_available_cents": sum(
            row["payout_available_cents"] for row in accrual_totals.values()
        ),
    }
    return {"totals": totals, "participants": participant_summaries}


def _status(due_cents: int, accrued_cents: int) -> str:
    if accrued_cents == 0:
        return "none"
    if due_cents <= 0:
        return "paid"
    if due_cents < accrued_cents:
        return "partial"
    return "unpaid"


def _allocate_proportionally(
    total_cents: int,
    rows: list[dict[str, object]],
    *,
    weight_key: str,
) -> dict[int, int]:
    total_weight = sum(max(0, int(row[weight_key])) for row in rows)
    if total_cents <= 0 or total_weight <= 0:
        return {int(row["id"]): 0 for row in rows}

    shares: dict[int, int] = {}
    remainders: list[tuple[int, int]] = []
    for row in rows:
        numerator = total_cents * max(0, int(row[weight_key]))
        share, remainder = divmod(numerator, total_weight)
        shares[int(row["id"])] = share
        remainders.append((remainder, int(row["id"])))

    leftover = total_cents - sum(shares.values())
    for _, accrual_id in sorted(remainders, key=lambda item: (-item[0], item[1]))[
        :leftover
    ]:
        shares[accrual_id] += 1
    return shares


def effective_accruals(
    connection: sqlite3.Connection,
    *,
    excluded_operation_id: int | None = None,
) -> list[dict[str, object]]:
    exclusion = " AND po.id <> ?" if excluded_operation_id is not None else ""
    values = (
        [excluded_operation_id, excluded_operation_id, excluded_operation_id]
        if excluded_operation_id is not None
        else []
    )
    rows = connection.execute(
        f"""
        WITH transfer_movements AS (
            SELECT ar.source_accrual_id AS accrual_id, 0 AS incoming_cents,
                   SUM(ar.amount_cents) AS outgoing_cents
            FROM accrual_reallocations ar
            JOIN payout_operations po ON po.id = ar.operation_id
            WHERE po.voided_at IS NULL{exclusion}
            GROUP BY ar.source_accrual_id
            UNION ALL
            SELECT ar.target_accrual_id AS accrual_id,
                   SUM(ar.amount_cents) AS incoming_cents, 0 AS outgoing_cents
            FROM accrual_reallocations ar
            JOIN payout_operations po ON po.id = ar.operation_id
            WHERE po.voided_at IS NULL{exclusion}
            GROUP BY ar.target_accrual_id
        ), transfer_totals AS (
            SELECT accrual_id, SUM(incoming_cents) AS incoming_cents,
                   SUM(outgoing_cents) AS outgoing_cents
            FROM transfer_movements GROUP BY accrual_id
        ), payout_totals AS (
            SELECT pa.accrual_id, SUM(pa.amount_cents) AS paid_cents
            FROM payout_allocations pa
            JOIN payout_operations po ON po.id = pa.operation_id
            WHERE po.voided_at IS NULL{exclusion}
            GROUP BY pa.accrual_id
        ), receipt_totals AS (
            SELECT ra.accrual_id, SUM(ra.amount_cents) AS paid_cents
            FROM receipt_allocations ra
            JOIN receipts r ON r.id = ra.receipt_id
            WHERE r.voided_at IS NULL
            GROUP BY ra.accrual_id
        ), work_receipt_totals AS (
            SELECT work_id, SUM(amount_cents) AS received_cents
            FROM receipts
            WHERE voided_at IS NULL
            GROUP BY work_id
        )
        SELECT a.id, a.work_id, a.participant_id, p.name AS participant_name,
               w.project_id, pr.name AS project_name, w.title AS work_title,
               w.reference, w.work_date, w.amount_cents AS work_amount_cents,
               w.deduction_cents, w.calculation_lead_id,
               w.voided_at AS work_voided_at,
               COALESCE(wrt.received_cents, 0) AS received_cents,
               a.calculated_amount_cents AS calculated_amount_cents,
               a.amount_cents + COALESCE(t.incoming_cents, 0)
                   - COALESCE(t.outgoing_cents, 0) AS amount_cents,
               COALESCE(pt.paid_cents, 0) + COALESCE(rt.paid_cents, 0) AS paid_cents,
               COALESCE(pt.paid_cents, 0) AS payout_paid_cents,
               COALESCE(rt.paid_cents, 0) AS receipt_paid_cents
        FROM accruals a
        JOIN participants p ON p.id = a.participant_id
        JOIN works w ON w.id = a.work_id
        JOIN projects pr ON pr.id = w.project_id
        LEFT JOIN transfer_totals t ON t.accrual_id = a.id
        LEFT JOIN payout_totals pt ON pt.accrual_id = a.id
        LEFT JOIN receipt_totals rt ON rt.accrual_id = a.id
        LEFT JOIN work_receipt_totals wrt ON wrt.work_id = w.id
        ORDER BY p.name COLLATE NOCASE, w.work_date DESC, a.id
        """,
        values,
    ).fetchall()

    result = [dict(row) for row in rows]
    work_accruals: dict[int, list[dict[str, object]]] = {}
    for row in result:
        work_accruals.setdefault(row["work_id"], []).append(row)

    for work_rows in work_accruals.values():
        work_amount_cents = int(work_rows[0]["work_amount_cents"])
        total_accrued_cents = sum(int(row["amount_cents"]) for row in work_rows)
        received_cents = min(int(work_rows[0]["received_cents"]), work_amount_cents)
        funded_cents = (
            (total_accrued_cents * received_cents + work_amount_cents // 2)
            // work_amount_cents
            if work_amount_cents > 0 and work_rows[0]["work_voided_at"] is None
            else 0
        )
        lead_id = work_rows[0]["calculation_lead_id"]
        lead_rows = (
            [row for row in work_rows if row["participant_id"] == lead_id]
            if lead_id is not None
            else []
        )
        lead_paid_cents = sum(
            int(row["receipt_paid_cents"]) + int(row["payout_paid_cents"])
            for row in lead_rows
        )
        payout_rows = [row for row in work_rows if row not in lead_rows]
        if not lead_rows:
            payout_rows = work_rows
        payout_pool_cents = max(0, funded_cents - lead_paid_cents)
        funded_shares = _allocate_proportionally(
            payout_pool_cents,
            payout_rows,
            weight_key="amount_cents",
        )
        for row in work_rows:
            if row in lead_rows:
                due_cents = int(row["amount_cents"]) - int(row["paid_cents"])
                row["payout_available_cents"] = min(due_cents, 0)
                continue
            due_cents = int(row["amount_cents"]) - int(row["paid_cents"])
            available_cents = max(
                0,
                funded_shares.get(int(row["id"]), 0)
                - int(row["receipt_paid_cents"])
                - int(row["payout_paid_cents"]),
            )
            row["payout_available_cents"] = min(due_cents, available_cents)

    return result


def rebuild_receipt_allocations(connection: sqlite3.Connection, work_id: int) -> None:
    work = connection.execute(
        "SELECT amount_cents, calculation_lead_id, voided_at FROM works WHERE id = ?",
        (work_id,),
    ).fetchone()
    connection.execute(
        """DELETE FROM receipt_allocations
           WHERE receipt_id IN (SELECT id FROM receipts WHERE work_id = ?)""",
        (work_id,),
    )
    if (
        work is None
        or work["voided_at"] is not None
        or work["calculation_lead_id"] is None
    ):
        return

    lead = connection.execute(
        """SELECT id, amount_cents FROM accruals
           WHERE work_id = ? AND participant_id = ?""",
        (work_id, work["calculation_lead_id"]),
    ).fetchone()
    if lead is None:
        return
    effective_lead_amount = connection.execute(
        """SELECT amount_cents + COALESCE((
                   SELECT SUM(ar.amount_cents)
                   FROM accrual_reallocations ar
                   JOIN payout_operations po ON po.id = ar.operation_id
                   WHERE ar.target_accrual_id = accruals.id AND po.voided_at IS NULL
               ), 0) - COALESCE((
                   SELECT SUM(ar.amount_cents)
                   FROM accrual_reallocations ar
                   JOIN payout_operations po ON po.id = ar.operation_id
                   WHERE ar.source_accrual_id = accruals.id AND po.voided_at IS NULL
               ), 0) AS amount_cents
           FROM accruals WHERE id = ?""",
        (lead["id"],),
    ).fetchone()["amount_cents"]
    if effective_lead_amount <= 0 or work["amount_cents"] <= 0:
        return

    manual_payout_cents = connection.execute(
        """SELECT COALESCE(SUM(pa.amount_cents), 0)
           FROM payout_allocations pa
           JOIN payout_operations po ON po.id = pa.operation_id
           WHERE pa.accrual_id = ? AND po.voided_at IS NULL""",
        (lead["id"],),
    ).fetchone()[0]
    maximum_receipt_closure = max(0, effective_lead_amount - manual_payout_cents)
    if maximum_receipt_closure <= 0:
        return

    receipts = connection.execute(
        """SELECT id, amount_cents FROM receipts
           WHERE work_id = ? AND voided_at IS NULL
           ORDER BY receipt_date, id""",
        (work_id,),
    ).fetchall()
    total_received_cents = sum(row["amount_cents"] for row in receipts)
    total_received_cents = min(total_received_cents, work["amount_cents"])
    target_paid_cents = min(
        maximum_receipt_closure,
        (effective_lead_amount * total_received_cents + work["amount_cents"] // 2)
        // work["amount_cents"],
    )
    if not receipts or target_paid_cents <= 0:
        return

    cumulative_received = 0
    previous_target = 0
    for receipt in receipts:
        cumulative_received += receipt["amount_cents"]
        cumulative_target = min(
            maximum_receipt_closure,
            (effective_lead_amount * cumulative_received + work["amount_cents"] // 2)
            // work["amount_cents"],
        )
        allocation = cumulative_target - previous_target
        if allocation > 0:
            connection.execute(
                """INSERT INTO receipt_allocations
                   (receipt_id, accrual_id, amount_cents) VALUES (?, ?, ?)""",
                (receipt["id"], lead["id"], allocation),
            )
        previous_target = cumulative_target


def work_list(connection: sqlite3.Connection) -> list[dict[str, object]]:
    work_rows = connection.execute(
        """
        SELECT w.id, w.project_id, pr.name AS project_name, w.title, w.reference,
               w.notes, w.work_date, w.amount_cents, w.deduction_basis_points,
               w.distribution_mode, w.created_at,
               w.deduction_cents, w.calculation_lead_id, w.voided_at, w.void_reason,
               COALESCE((SELECT SUM(r.amount_cents) FROM receipts r
                         WHERE r.work_id = w.id AND r.voided_at IS NULL), 0) AS received_cents
        FROM works w
        JOIN projects pr ON pr.id = w.project_id
        ORDER BY w.work_date DESC, w.id DESC
        """
    ).fetchall()
    receipt_rows = connection.execute(
        """
        SELECT r.id, r.work_id, r.receipt_date, r.amount_cents, r.reference,
               r.voided_at, r.void_reason, ra.amount_cents AS lead_paid_cents
        FROM receipts r
        LEFT JOIN receipt_allocations ra ON ra.receipt_id = r.id
        ORDER BY r.receipt_date DESC, r.id DESC
        """
    ).fetchall()
    accrual_rows = effective_accruals(connection)
    operation_rows = connection.execute(
        """
        SELECT po.id, po.operation_date, po.reference, po.voided_at, po.void_reason,
               pa.accrual_id, pa.amount_cents, a.work_id, p.name AS participant_name
        FROM payout_operations po
        JOIN payout_allocations pa ON pa.operation_id = po.id
        JOIN accruals a ON a.id = pa.accrual_id
        JOIN participants p ON p.id = a.participant_id
        ORDER BY po.operation_date DESC, po.id DESC
        """
    ).fetchall()
    reallocation_rows = connection.execute(
        """SELECT ar.operation_id, ar.amount_cents,
                  source.participant_id AS source_participant_id,
                  source_person.name AS source_name,
                  target.participant_id AS target_participant_id,
                  target_person.name AS target_name,
                  source.work_id
           FROM accrual_reallocations ar
           JOIN payout_operations po ON po.id = ar.operation_id
           JOIN accruals source ON source.id = ar.source_accrual_id
           JOIN participants source_person ON source_person.id = source.participant_id
           JOIN accruals target ON target.id = ar.target_accrual_id
           JOIN participants target_person ON target_person.id = target.participant_id
           WHERE po.voided_at IS NULL
           ORDER BY ar.id"""
    ).fetchall()

    receipts_by_work: dict[int, list[dict[str, object]]] = {}
    for row in receipt_rows:
        receipts_by_work.setdefault(row["work_id"], []).append(
            {
                "id": row["id"],
                "date": row["receipt_date"],
                "amount_cents": row["amount_cents"],
                "reference": row["reference"],
                "lead_paid_cents": row["lead_paid_cents"] or 0,
                "voided_at": row["voided_at"],
                "void_reason": row["void_reason"],
            }
        )

    accruals_by_work: dict[int, list[dict[str, object]]] = {}
    for row in accrual_rows:
        due_cents = row["amount_cents"] - row["paid_cents"]
        accruals_by_work.setdefault(row["work_id"], []).append(
            {
                "id": row["id"],
                "participant_id": row["participant_id"],
                "participant_name": row["participant_name"],
                "work_id": row["work_id"],
                "calculated_amount_cents": row["calculated_amount_cents"],
                "amount_cents": row["amount_cents"],
                "paid_cents": row["paid_cents"],
                "receipt_paid_cents": row["receipt_paid_cents"],
                "payout_paid_cents": row["payout_paid_cents"],
                "due_cents": due_cents,
                "payout_available_cents": row["payout_available_cents"],
                "status": _status(due_cents, row["amount_cents"]),
            }
        )

    operations_by_work: dict[int, dict[int, dict[str, object]]] = {}
    for row in operation_rows:
        operation = operations_by_work.setdefault(row["work_id"], {}).setdefault(
            row["id"],
            {
                "id": row["id"],
                "date": row["operation_date"],
                "reference": row["reference"],
                "voided_at": row["voided_at"],
                "void_reason": row["void_reason"],
                "allocations": [],
                "reallocations": [],
            },
        )
        operation["allocations"].append(
            {
                "accrual_id": row["accrual_id"],
                "participant_name": row["participant_name"],
                "amount_cents": row["amount_cents"],
            }
        )
    for row in reallocation_rows:
        operation = operations_by_work.get(row["work_id"], {}).get(row["operation_id"])
        if operation is not None:
            operation["reallocations"].append(
                {
                    "source_participant_id": row["source_participant_id"],
                    "source_name": row["source_name"],
                    "target_participant_id": row["target_participant_id"],
                    "target_name": row["target_name"],
                    "amount_cents": row["amount_cents"],
                }
            )

    result: list[dict[str, object]] = []
    for row in work_rows:
        allocations = accruals_by_work.get(row["id"], [])
        accrued_cents = sum(allocation["amount_cents"] for allocation in allocations)
        paid_cents = sum(allocation["paid_cents"] for allocation in allocations)
        payout_paid_cents = sum(
            allocation["payout_paid_cents"] for allocation in allocations
        )
        due_cents = accrued_cents - paid_cents
        payout_available_cents = sum(
            allocation["payout_available_cents"] for allocation in allocations
        )
        result.append(
            {
                "id": row["id"],
                "project_id": row["project_id"],
                "project_name": row["project_name"],
                "title": row["title"],
                "reference": row["reference"],
                "notes": row["notes"],
                "date": row["work_date"],
                "created_at": row["created_at"],
                "amount_cents": row["amount_cents"],
                "distribution_mode": row["distribution_mode"],
                "deduction_basis_points": row["deduction_basis_points"],
                "deduction_cents": row["deduction_cents"],
                "calculation_lead_id": row["calculation_lead_id"],
                "net_amount_cents": row["amount_cents"] - row["deduction_cents"]
                if row["distribution_mode"] == "equal"
                else accrued_cents,
                "received_cents": row["received_cents"],
                "accrued_cents": accrued_cents,
                "paid_cents": paid_cents,
                "payout_paid_cents": payout_paid_cents,
                "due_cents": due_cents,
                "payout_available_cents": payout_available_cents,
                "status": "cancelled"
                if row["voided_at"]
                else _status(due_cents, accrued_cents),
                "voided_at": row["voided_at"],
                "void_reason": row["void_reason"],
                "receipts": receipts_by_work.get(row["id"], []),
                "allocations": allocations,
                "operations": list(operations_by_work.get(row["id"], {}).values()),
            }
        )
    return result


def payout_operation_list(connection: sqlite3.Connection) -> list[dict[str, object]]:
    operation_rows = connection.execute(
        """SELECT id, operation_date, reference, voided_at, void_reason
           FROM payout_operations ORDER BY operation_date DESC, id DESC"""
    ).fetchall()
    allocation_rows = connection.execute(
        """SELECT pa.operation_id, pa.accrual_id, pa.amount_cents,
                  a.participant_id, p.name AS participant_name,
                  w.project_id, pr.name AS project_name, w.title AS work_title,
                  w.reference AS work_reference
           FROM payout_allocations pa
           JOIN accruals a ON a.id = pa.accrual_id
           JOIN participants p ON p.id = a.participant_id
           JOIN works w ON w.id = a.work_id
           JOIN projects pr ON pr.id = w.project_id
           ORDER BY p.name COLLATE NOCASE, pr.name COLLATE NOCASE,
                    w.work_date DESC, w.title COLLATE NOCASE"""
    ).fetchall()
    operations: dict[int, dict[str, object]] = {}
    for row in operation_rows:
        operations[row["id"]] = {
            "id": row["id"],
            "date": row["operation_date"],
            "reference": row["reference"],
            "voided_at": row["voided_at"],
            "void_reason": row["void_reason"],
            "total_cents": 0,
            "participants": {},
            "projects": {},
            "allocations": [],
        }

    for row in allocation_rows:
        operation = operations.get(row["operation_id"])
        if operation is None:
            continue
        amount = row["amount_cents"]
        operation["total_cents"] += amount
        participants = operation["participants"]
        participant = participants.setdefault(
            row["participant_id"],
            {
                "id": row["participant_id"],
                "name": row["participant_name"],
                "total_cents": 0,
                "projects": {},
            },
        )
        participant["total_cents"] += amount
        projects = participant["projects"]
        project = projects.setdefault(
            row["project_id"],
            {
                "id": row["project_id"],
                "name": row["project_name"],
                "amount_cents": 0,
            },
        )
        project["amount_cents"] += amount
        operation_projects = operation["projects"]
        operation_project = operation_projects.setdefault(
            row["project_id"],
            {
                "id": row["project_id"],
                "name": row["project_name"],
                "amount_cents": 0,
            },
        )
        operation_project["amount_cents"] += amount
        operation["allocations"].append(
            {
                "accrual_id": row["accrual_id"],
                "amount_cents": amount,
                "participant_id": row["participant_id"],
                "participant_name": row["participant_name"],
                "project_id": row["project_id"],
                "project_name": row["project_name"],
                "work_title": row["work_title"],
                "reference": row["work_reference"],
            }
        )

    result = []
    for operation in operations.values():
        participants = sorted(
            operation.pop("participants").values(),
            key=lambda row: row["name"].casefold(),
        )
        for participant in participants:
            participant["projects"] = sorted(
                participant["projects"].values(), key=lambda row: row["name"].casefold()
            )
        operation["participants"] = participants
        operation["projects"] = sorted(
            operation["projects"].values(), key=lambda row: row["name"].casefold()
        )
        result.append(operation)
    return result


def metadata(connection: sqlite3.Connection) -> dict[str, object]:
    projects = connection.execute(
        "SELECT id, name, status FROM projects ORDER BY name COLLATE NOCASE"
    ).fetchall()
    participants = connection.execute(
        "SELECT id, name, is_calculation_lead FROM participants ORDER BY id"
    ).fetchall()
    outstanding = [
        {
            "accrual_id": row["id"],
            "participant_id": row["participant_id"],
            "project_id": row["project_id"],
            "calculated_amount_cents": row["calculated_amount_cents"],
            "amount_cents": row["amount_cents"],
            "due_cents": row["amount_cents"] - row["paid_cents"],
            "payout_available_cents": row["payout_available_cents"],
            "participant_name": row["participant_name"],
            "work_title": row["work_title"],
            "reference": row["reference"],
            "project_name": row["project_name"],
        }
        for row in effective_accruals(connection)
        if row["work_voided_at"] is None and row["payout_available_cents"] != 0
    ]
    outstanding.sort(
        key=lambda row: (
            row["project_name"].casefold(),
            row["work_title"].casefold(),
            row["participant_name"].casefold(),
        )
    )
    return {
        "projects": [dict(row) for row in projects],
        "participants": [dict(row) for row in participants],
        "outstanding": outstanding,
    }
