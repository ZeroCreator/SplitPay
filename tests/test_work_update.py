import asyncio

import httpx2

from app.config import Settings
from app.db import connect, initialize
from app.main import create_app


def _seed_project_and_team(database_path):
    initialize(database_path)
    with connect(database_path) as connection:
        project_id = connection.execute(
            "INSERT INTO projects (name, name_key) VALUES (?, ?)",
            ("Проект", "проект"),
        ).lastrowid
        participant_ids = [
            connection.execute(
                """INSERT INTO participants (name, name_key, is_calculation_lead)
                   VALUES (?, ?, ?)""",
                (name, name.casefold(), int(index == 0)),
            ).lastrowid
            for index, name in enumerate(("Ведущий", "Участник 2", "Участник 3"))
        ]
    return project_id, participant_ids


def _seed_manually_adjusted_work(database_path):
    initialize(database_path)
    with connect(database_path) as connection:
        project_id = connection.execute(
            "INSERT INTO projects (name, name_key) VALUES (?, ?)",
            ("Проект", "проект"),
        ).lastrowid
        participant_ids = [
            connection.execute(
                """INSERT INTO participants (name, name_key, is_calculation_lead)
                   VALUES (?, ?, ?)""",
                (name, name.casefold(), int(index == 0)),
            ).lastrowid
            for index, name in enumerate(("Ведущий", "Участник 2", "Участник 3"))
        ]
        work_id = connection.execute(
            """INSERT INTO works
               (project_id, calculation_lead_id, title, reference, work_date,
                amount_cents, deduction_basis_points, deduction_cents,
                distribution_mode)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'equal')""",
            (
                project_id,
                participant_ids[0],
                "Старый счёт",
                "Счёт 17",
                "2025-01-15",
                90000,
                600,
                5400,
            ),
        ).lastrowid
        accrual_ids = {}
        for participant_id, amount_cents in zip(
            participant_ids, (40000, 24600, 20000), strict=True
        ):
            accrual_ids[participant_id] = connection.execute(
                """INSERT INTO accruals
                   (work_id, participant_id, amount_cents, calculated_amount_cents)
                   VALUES (?, ?, ?, ?)""",
                (work_id, participant_id, amount_cents, 28200),
            ).lastrowid

        receipt_id = connection.execute(
            """INSERT INTO receipts (work_id, receipt_date, amount_cents, reference)
               VALUES (?, ?, ?, ?)""",
            (work_id, "2025-02-01", 90000, "Поступление"),
        ).lastrowid
        connection.execute(
            """INSERT INTO receipt_allocations (receipt_id, accrual_id, amount_cents)
               VALUES (?, ?, ?)""",
            (receipt_id, accrual_ids[participant_ids[0]], 40000),
        )

        for participant_id, amount_cents in zip(
            participant_ids[1:], (24600, 20000), strict=True
        ):
            operation_id = connection.execute(
                """INSERT INTO payout_operations (operation_date, reference)
                   VALUES (?, ?)""",
                ("2025-02-02", "Выплата"),
            ).lastrowid
            connection.execute(
                """INSERT INTO payout_allocations
                   (operation_id, accrual_id, amount_cents) VALUES (?, ?, ?)""",
                (operation_id, accrual_ids[participant_id], amount_cents),
            )

    return project_id, work_id, participant_ids


def test_date_update_preserves_manual_accruals_and_closed_status(tmp_path):
    database_path = tmp_path / "splitpay.sqlite3"
    project_id, participant_ids = _seed_project_and_team(database_path)
    application = create_app(Settings(database_path=database_path, auth_required=False))

    async def scenario():
        transport = httpx2.ASGITransport(app=application)
        async with httpx2.AsyncClient(
            transport=transport, base_url="http://splitpay.test"
        ) as client:
            create_response = await client.post(
                "/api/works",
                json={
                    "project_id": project_id,
                    "title": "Старый счёт",
                    "reference": "Счёт 17",
                    "work_date": "2025-01-15",
                    "amount": "900",
                    "deduction_percent": "6",
                },
            )
            assert create_response.status_code == 201
            work_id = create_response.json()["id"]
            works_response = await client.get("/api/works")
            assert works_response.status_code == 200
            created_work = next(
                work for work in works_response.json() if work["id"] == work_id
            )
            accrual_ids = {
                allocation["participant_id"]: allocation["id"]
                for allocation in created_work["allocations"]
            }
            receipt_response = await client.post(
                f"/api/works/{work_id}/receipts",
                json={
                    "record_date": "2025-02-01",
                    "amount": "900",
                    "reference": "Поступление",
                },
            )
            assert receipt_response.status_code == 201

            for participant_id, amount_cents in zip(
                participant_ids, (40000, 24600, 20000), strict=True
            ):
                adjustment_response = await client.put(
                    f"/api/participants/{participant_id}/accruals",
                    json={
                        "adjustments": [
                            {
                                "accrual_id": accrual_ids[participant_id],
                                "amount_cents": amount_cents,
                            }
                        ]
                    },
                )
                assert adjustment_response.status_code == 200

            for participant_id, amount in zip(
                participant_ids[1:], ("246", "200"), strict=True
            ):
                payout_response = await client.post(
                    "/api/payout-operations",
                    json={
                        "participant_id": participant_id,
                        "operation_date": "2025-02-02",
                        "reference": "Выплата",
                        "allocations": [
                            {
                                "accrual_id": accrual_ids[participant_id],
                                "amount": amount,
                            }
                        ],
                    },
                )
                assert payout_response.status_code == 201

            before_response = await client.get("/api/works")
            assert before_response.status_code == 200
            before = next(
                work for work in before_response.json() if work["id"] == work_id
            )
            assert before["status"] == "paid"

            update_response = await client.put(
                f"/api/works/{work_id}",
                json={
                    "project_id": project_id,
                    "title": "Старый счёт",
                    "reference": "Счёт 17",
                    "work_date": "2020-12-01",
                    "amount": "900",
                    "deduction_percent": "6",
                },
            )
            assert update_response.status_code == 200

            after_response = await client.get("/api/works")
            assert after_response.status_code == 200
            after = next(
                work for work in after_response.json() if work["id"] == work_id
            )

        return before, after, participant_ids

    before, after, participant_ids = asyncio.run(scenario())
    assert after["date"] == "2020-12-01"
    assert after["status"] == "paid"
    for field in (
        "amount_cents",
        "deduction_cents",
        "accrued_cents",
        "paid_cents",
        "due_cents",
        "payout_available_cents",
    ):
        assert after[field] == before[field]
    assert {
        allocation["participant_id"]: (
            allocation["amount_cents"],
            allocation["paid_cents"],
        )
        for allocation in after["allocations"]
    } == {
        participant_ids[0]: (40000, 40000),
        participant_ids[1]: (24600, 24600),
        participant_ids[2]: (20000, 20000),
    }
    assert after["receipts"][0]["lead_paid_cents"] == 40000


def test_amount_update_recalculates_accruals(tmp_path):
    database_path = tmp_path / "splitpay.sqlite3"
    project_id, work_id, participant_ids = _seed_manually_adjusted_work(database_path)
    application = create_app(Settings(database_path=database_path, auth_required=False))

    async def scenario():
        transport = httpx2.ASGITransport(app=application)
        async with httpx2.AsyncClient(
            transport=transport, base_url="http://splitpay.test"
        ) as client:
            update_response = await client.put(
                f"/api/works/{work_id}",
                json={
                    "project_id": project_id,
                    "title": "Старый счёт",
                    "reference": "Счёт 17",
                    "work_date": "2025-01-15",
                    "amount": "1000",
                    "deduction_percent": "6",
                },
            )
            assert update_response.status_code == 200
            works_response = await client.get("/api/works")
            assert works_response.status_code == 200
            return next(work for work in works_response.json() if work["id"] == work_id)

    updated = asyncio.run(scenario())
    assert updated["amount_cents"] == 100000
    assert updated["status"] == "partial"
    assert {
        allocation["participant_id"]: allocation["amount_cents"]
        for allocation in updated["allocations"]
    } == {
        participant_ids[0]: 31400,
        participant_ids[1]: 31300,
        participant_ids[2]: 31300,
    }
