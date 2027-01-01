import sqlite3
from threading import Thread

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connect, initialize
from app.logic import metadata, work_list
from app.main import create_app


def make_client(database_path, *, auth_required=False):
    settings = Settings(database_path=database_path, auth_required=auth_required)
    return TestClient(create_app(settings))


def authenticate(client):
    client.headers.update({"x-forwarded-email": "test-user"})
    assert client.get("/api/session").json()["authenticated"]


def add_team(client):
    first = client.post("/api/participants", json={"name": "Анна"})
    second = client.post("/api/participants", json={"name": "Борис"})
    third = client.post("/api/participants", json={"name": "Вера"})
    assert first.status_code == second.status_code == third.status_code == 201
    participants = [first.json(), second.json(), third.json()]
    lead = client.post(f"/api/participants/{participants[2]['id']}/calculation-lead")
    assert lead.status_code == 200
    return participants


def create_base_records(client):
    project = client.post("/api/projects", json={"name": "Пример проекта"})
    participants = add_team(client)
    assert project.status_code == 201
    work = client.post(
        "/api/works",
        json={
            "project_id": project.json()["id"],
            "title": "Сайт команды",
            "reference": "СЧ-17",
            "work_date": "2026-01-10",
            "amount": "1000.00",
            "deduction_percent": "10",
        },
    )
    assert work.status_code == 201
    return project.json(), participants, work.json()


def test_three_person_split_whole_rubles_and_configurable_calculation_lead(tmp_path):
    with make_client(tmp_path / "splitpay.sqlite3") as client:
        authenticate(client)
        project = client.post("/api/projects", json={"name": "Пример проекта"})
        assert project.status_code == 201
        first = client.post("/api/participants", json={"name": "Анна"})
        second = client.post("/api/participants", json={"name": "Борис"})
        assert first.status_code == second.status_code == 201

        incomplete_roster_work = client.post(
            "/api/works",
            json={
                "project_id": project.json()["id"],
                "title": "Сумма до настройки команды",
                "work_date": "2026-03-01",
                "amount": "10.00",
                "deduction_percent": "0",
            },
        )
        assert incomplete_roster_work.status_code == 422

        third = client.post("/api/participants", json={"name": "Вера"})
        assert third.status_code == 201
        fourth = client.post("/api/participants", json={"name": "Глеб"})
        assert fourth.status_code == 409
        lead = client.post(f"/api/participants/{second.json()['id']}/calculation-lead")
        assert lead.status_code == 200
        team = client.get("/api/metadata").json()["participants"]
        assert [row["id"] for row in team if row["is_calculation_lead"]] == [
            second.json()["id"]
        ]

        calculation = client.post(
            "/api/works",
            json={
                "project_id": project.json()["id"],
                "title": "Распределение после удержания",
                "work_date": "2026-03-01",
                "amount": "10.00",
                "deduction_percent": "12,5",
            },
        )
        assert calculation.status_code == 201
        assert calculation.json()["deduction_cents"] == 100
        assert calculation.json()["net_amount_cents"] == 900
        allocation_by_participant = {
            row["participant_id"]: row["amount_cents"]
            for row in calculation.json()["allocations"]
        }
        assert allocation_by_participant == {
            first.json()["id"]: 300,
            second.json()["id"]: 300,
            third.json()["id"]: 300,
        }

        rounded_deduction = client.post(
            "/api/works",
            json={
                "project_id": project.json()["id"],
                "title": "Округление удержания до рубля",
                "work_date": "2026-03-02",
                "amount": "10",
                "deduction_percent": "5",
            },
        )
        assert rounded_deduction.status_code == 201
        assert rounded_deduction.json()["deduction_cents"] == 100
        assert rounded_deduction.json()["net_amount_cents"] == 900
        assert [
            row["amount_cents"] for row in rounded_deduction.json()["allocations"]
        ] == [
            300,
            300,
            300,
        ]

        remainder = client.post(
            "/api/works",
            json={
                "project_id": project.json()["id"],
                "title": "Остаток ведущему",
                "work_date": "2026-03-02",
                "amount": "10",
                "deduction_percent": "0",
            },
        )
        assert remainder.status_code == 201
        remainder_by_participant = {
            row["participant_id"]: row["amount_cents"]
            for row in remainder.json()["allocations"]
        }
        assert remainder_by_participant == {
            first.json()["id"]: 300,
            second.json()["id"]: 400,
            third.json()["id"]: 300,
        }

        fractional_ruble = client.post(
            "/api/works",
            json={
                "project_id": project.json()["id"],
                "title": "Сумма с копейками",
                "work_date": "2026-03-02",
                "amount": "10.01",
                "deduction_percent": "0",
            },
        )
        assert fractional_ruble.status_code == 422
        too_small = client.post(
            "/api/works",
            json={
                "project_id": project.json()["id"],
                "title": "Сумма меньше трёх рублей",
                "work_date": "2026-03-02",
                "amount": "2",
                "deduction_percent": "0",
            },
        )
        assert too_small.status_code == 422
        invalid_percent = client.post(
            "/api/works",
            json={
                "project_id": project.json()["id"],
                "title": "Недопустимый процент",
                "work_date": "2026-03-03",
                "amount": "10.00",
                "deduction_percent": "100",
            },
        )
        assert invalid_percent.status_code == 422
        assert len(client.get("/api/works").json()) == 3


def test_three_person_calculation_partial_receipts_grouped_payouts_and_cancellation(
    tmp_path,
):
    with make_client(tmp_path / "splitpay.sqlite3", auth_required=True) as client:
        assert client.get("/").status_code == 200
        assert client.get("/static/app.js").status_code == 200
        assert client.get("/api/dashboard").status_code == 401
        authenticate(client)
        project, participants, work = create_base_records(client)

        first_receipt = client.post(
            f"/api/works/{work['id']}/receipts",
            json={
                "record_date": "2026-01-15",
                "amount": "250.00",
                "reference": "Платёж 1",
            },
        )
        second_receipt = client.post(
            f"/api/works/{work['id']}/receipts",
            json={
                "record_date": "2026-01-31",
                "amount": "750.00",
                "reference": "Платёж 2",
            },
        )
        assert first_receipt.status_code == second_receipt.status_code == 201
        receipt_update = client.put(
            f"/api/receipts/{first_receipt.json()['id']}",
            json={
                "record_date": "2026-01-15",
                "amount": "200.00",
                "reference": "Платёж 1 исправлен",
            },
        )
        assert receipt_update.status_code == 200
        partial_records = client.get("/api/works").json()[0]["receipts"]
        assert {row["id"]: row["lead_paid_cents"] for row in partial_records} == {
            first_receipt.json()["id"]: 6000,
            second_receipt.json()["id"]: 22500,
        }
        receipt_restore = client.put(
            f"/api/receipts/{first_receipt.json()['id']}",
            json={
                "record_date": "2026-01-15",
                "amount": "250.00",
                "reference": "Платёж 1",
            },
        )
        assert receipt_restore.status_code == 200
        over_receipt = client.post(
            f"/api/works/{work['id']}/receipts",
            json={"record_date": "2026-01-31", "amount": "0.01"},
        )
        assert over_receipt.status_code == 422

        work_record = client.get("/api/works").json()[0]
        accrual_ids = {
            row["participant_id"]: row["id"] for row in work_record["allocations"]
        }
        assert work_record["deduction_basis_points"] == 1000
        assert work_record["distribution_mode"] == "equal"
        assert work_record["deduction_cents"] == 10000
        assert work_record["net_amount_cents"] == 90000
        assert [row["amount_cents"] for row in work_record["allocations"]] == [
            30000
        ] * 3

        first_operation = client.post(
            "/api/payout-operations",
            json={
                "participant_id": participants[0]["id"],
                "operation_date": "2026-01-20",
                "reference": "БАНК-1",
                "allocations": [
                    {
                        "accrual_id": accrual_ids[participants[0]["id"]],
                        "amount": "100.00",
                    },
                ],
            },
        )
        assert first_operation.status_code == 201
        operation_record = client.get(
            f"/api/payout-operations/{first_operation.json()['id']}"
        )
        assert operation_record.status_code == 200
        assert len(operation_record.json()["allocations"]) == 1
        second_participant_operation = client.post(
            "/api/payout-operations",
            json={
                "participant_id": participants[1]["id"],
                "operation_date": "2026-01-20",
                "reference": "БАНК-1-Б",
                "allocations": [
                    {
                        "accrual_id": accrual_ids[participants[1]["id"]],
                        "amount": "50.00",
                    }
                ],
            },
        )
        assert second_participant_operation.status_code == 201
        operation_update = client.put(
            f"/api/payout-operations/{first_operation.json()['id']}",
            json={
                "participant_id": participants[0]["id"],
                "operation_date": "2026-01-20",
                "reference": "БАНК-1-исправлен",
                "allocations": [
                    {
                        "accrual_id": accrual_ids[participants[0]["id"]],
                        "amount": "100.00",
                    },
                ],
            },
        )
        assert operation_update.status_code == 200
        assert (
            client.get(f"/api/payout-operations/{first_operation.json()['id']}").json()[
                "reference"
            ]
            == "БАНК-1-исправлен"
        )
        assert len(client.get("/api/metadata").json()["outstanding"]) == 2

        over_payout = client.post(
            "/api/payout-operations",
            json={
                "participant_id": participants[0]["id"],
                "operation_date": "2026-01-21",
                "allocations": [
                    {
                        "accrual_id": accrual_ids[participants[0]["id"]],
                        "amount": "200.01",
                    }
                ],
            },
        )
        assert over_payout.status_code == 201
        overpaid_allocations = {
            row["participant_name"]: row
            for row in client.get("/api/works").json()[0]["allocations"]
        }
        assert overpaid_allocations["Анна"]["amount_cents"] == 30001
        assert overpaid_allocations["Вера"]["amount_cents"] == 29999
        overpayment_operation = next(
            operation
            for operation in client.get("/api/works").json()[0]["operations"]
            if operation["id"] == over_payout.json()["id"]
        )
        assert overpayment_operation["reallocations"][0]["amount_cents"] == 1

        second_operation = client.post(
            "/api/payout-operations",
            json={
                "participant_id": participants[0]["id"],
                "operation_date": "2026-02-01",
                "reference": "БАНК-2",
                "allocations": [
                    {
                        "accrual_id": accrual_ids[participants[0]["id"]],
                        "amount": "200.00",
                    }
                ],
            },
        )
        assert second_operation.status_code == 201

        january = client.get(
            "/api/dashboard",
            params={
                "from_date": "2026-01-01",
                "to_date": "2026-01-31",
                "project_id": project["id"],
            },
        ).json()
        assert january["totals"] == {
            "received_cents": 100000,
            "accrued_cents": 90000,
            "paid_cents": 45000,
            "due_cents": 25000,
            "payout_available_cents": 25000,
        }
        january_participants = {row["name"]: row for row in january["participants"]}
        assert january_participants["Анна"]["paid_cents"] == 30001
        assert january_participants["Анна"]["payout_paid_cents"] == 30001
        assert january_participants["Анна"]["due_cents"] == 0
        assert january_participants["Борис"]["paid_cents"] == 5000
        assert january_participants["Борис"]["payout_paid_cents"] == 5000
        assert january_participants["Борис"]["due_cents"] == 25000
        assert january_participants["Вера"]["paid_cents"] == 9999
        assert january_participants["Вера"]["payout_paid_cents"] == 0
        assert january_participants["Вера"]["due_cents"] == 0

        assert (
            client.post(
                f"/api/payout-operations/{first_operation.json()['id']}/void",
                json={"reason": "Исправление банковской операции"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/payout-operations/{second_participant_operation.json()['id']}/void",
                json={"reason": "Исправление банковской операции"},
            ).status_code
            == 200
        )
        corrected = client.get(
            "/api/dashboard",
            params={"from_date": "2026-01-01", "to_date": "2026-01-31"},
        ).json()
        assert corrected["totals"]["paid_cents"] == 30000
        assert corrected["totals"]["due_cents"] == 40000

        work_history = client.get("/api/works").json()[0]
        operation = next(
            item
            for item in work_history["operations"]
            if item["reference"] == "БАНК-1-исправлен"
        )
        assert operation["voided_at"] is not None
        assert operation["void_reason"] == "Исправление банковской операции"
        assert client.delete(f"/api/works/{work['id']}").status_code == 409
        assert (
            client.post(
                f"/api/works/{work['id']}/void",
                json={"reason": "Исправление расчёта"},
            ).status_code
            == 409
        )

        assert (
            client.post(
                f"/api/payout-operations/{second_operation.json()['id']}/void",
                json={"reason": "Исправление банковской операции"},
            ).status_code
            == 200
        )
        assert (
            client.post(
                f"/api/payout-operations/{over_payout.json()['id']}/void",
                json={"reason": "Исправление банковской операции"},
            ).status_code
            == 200
        )
        for receipt in work_history["receipts"]:
            assert (
                client.post(
                    f"/api/receipts/{receipt['id']}/void",
                    json={"reason": "Исправление поступления"},
                ).status_code
                == 200
            )
        assert (
            client.post(
                f"/api/works/{work['id']}/void",
                json={"reason": "Исправление расчёта"},
            ).status_code
            == 200
        )
        cancelled_summary = client.get(
            "/api/dashboard",
            params={"from_date": "2026-01-01", "to_date": "2026-02-28"},
        ).json()
        assert cancelled_summary["totals"] == {
            "received_cents": 0,
            "accrued_cents": 0,
            "paid_cents": 0,
            "due_cents": 0,
            "payout_available_cents": 0,
        }


def test_payout_edits_show_signed_balances_and_summary_edits_rebalance_lead(tmp_path):
    with make_client(tmp_path / "splitpay.sqlite3") as client:
        authenticate(client)
        _, participants, work = create_base_records(client)
        second_project = client.post("/api/projects", json={"name": "Второй проект"})
        second_work = client.post(
            "/api/works",
            json={
                "project_id": second_project.json()["id"],
                "title": "Вторая работа",
                "work_date": "2026-01-11",
                "amount": "1000.00",
                "deduction_percent": "10",
            },
        )
        assert second_work.status_code == 201
        first_receipt = client.post(
            f"/api/works/{work['id']}/receipts",
            json={"record_date": "2026-01-15", "amount": "1000.00"},
        )
        second_receipt = client.post(
            f"/api/works/{second_work.json()['id']}/receipts",
            json={"record_date": "2026-01-15", "amount": "1000.00"},
        )
        assert first_receipt.status_code == second_receipt.status_code == 201
        work_records = {
            record["id"]: record for record in client.get("/api/works").json()
        }
        accrual_ids = {
            work_id: {
                allocation["participant_id"]: allocation["id"]
                for allocation in record["allocations"]
            }
            for work_id, record in work_records.items()
        }

        first_accrual_id = accrual_ids[work["id"]][participants[0]["id"]]
        second_accrual_id = accrual_ids[second_work.json()["id"]][participants[0]["id"]]
        operation = client.post(
            "/api/payout-operations",
            json={
                "participant_id": participants[0]["id"],
                "operation_date": "2026-01-20",
                "allocations": [
                    {
                        "accrual_id": first_accrual_id,
                        "amount": "300.00",
                    },
                    {"accrual_id": second_accrual_id, "amount": "300.00"},
                ],
            },
        )
        assert operation.status_code == 201

        operation_update = client.put(
            f"/api/payout-operations/{operation.json()['id']}",
            json={
                "participant_id": participants[0]["id"],
                "operation_date": "2026-01-20",
                "allocations": [
                    {
                        "accrual_id": first_accrual_id,
                        "amount": "300.01",
                    },
                    {"accrual_id": second_accrual_id, "amount": "300.02"},
                ],
            },
        )
        assert operation_update.status_code == 200
        work_records = {
            record["id"]: record for record in client.get("/api/works").json()
        }
        first_allocations = {
            row["participant_id"]: row
            for row in work_records[work["id"]]["allocations"]
        }
        second_allocations = {
            row["participant_id"]: row
            for row in work_records[second_work.json()["id"]]["allocations"]
        }
        assert first_allocations[participants[0]["id"]]["due_cents"] == -1
        assert first_allocations[participants[0]["id"]]["payout_available_cents"] == -1
        assert second_allocations[participants[0]["id"]]["due_cents"] == -2
        assert second_allocations[participants[0]["id"]]["payout_available_cents"] == -2
        assert (
            first_allocations[participants[0]["id"]]["calculated_amount_cents"] == 30000
        )
        assert first_allocations[participants[0]["id"]]["amount_cents"] == 30000
        assert first_allocations[participants[2]["id"]]["amount_cents"] == 30000
        assert second_allocations[participants[2]["id"]]["amount_cents"] == 30000
        assert work_records[work["id"]]["payout_paid_cents"] == 30001
        assert work_records[second_work.json()["id"]]["payout_paid_cents"] == 30002
        outstanding = {
            row["accrual_id"]: row["payout_available_cents"]
            for row in client.get("/api/metadata").json()["outstanding"]
        }
        assert outstanding[first_accrual_id] == -1
        assert outstanding[second_accrual_id] == -2

        invalid_accrual = client.put(
            f"/api/participants/{participants[0]['id']}/accruals",
            json={
                "adjustments": [
                    {"accrual_id": first_accrual_id, "amount_cents": 0},
                ]
            },
        )
        assert invalid_accrual.status_code == 422
        assert (
            "Сумма начисления должна быть положительной"
            in invalid_accrual.json()["detail"][0]["msg"]
        )

        balance_update = client.put(
            f"/api/participants/{participants[0]['id']}/accruals",
            json={
                "adjustments": [
                    {"accrual_id": first_accrual_id, "amount_cents": 30001},
                    {"accrual_id": second_accrual_id, "amount_cents": 30002},
                ]
            },
        )
        assert balance_update.status_code == 200
        work_records = {
            record["id"]: record for record in client.get("/api/works").json()
        }
        first_allocations = {
            row["participant_id"]: row
            for row in work_records[work["id"]]["allocations"]
        }
        second_allocations = {
            row["participant_id"]: row
            for row in work_records[second_work.json()["id"]]["allocations"]
        }
        assert first_allocations[participants[0]["id"]]["amount_cents"] == 30001
        assert (
            first_allocations[participants[0]["id"]]["calculated_amount_cents"] == 30000
        )
        assert first_allocations[participants[0]["id"]]["due_cents"] == 0
        assert first_allocations[participants[0]["id"]]["payout_paid_cents"] == 30001
        assert first_allocations[participants[2]["id"]]["amount_cents"] == 29999
        assert (
            first_allocations[participants[2]["id"]]["calculated_amount_cents"] == 30000
        )
        assert second_allocations[participants[0]["id"]]["amount_cents"] == 30002
        assert (
            second_allocations[participants[0]["id"]]["calculated_amount_cents"]
            == 30000
        )
        assert second_allocations[participants[0]["id"]]["due_cents"] == 0
        assert second_allocations[participants[2]["id"]]["amount_cents"] == 29998
        assert not any(
            row["accrual_id"] in {first_accrual_id, second_accrual_id}
            for row in client.get("/api/metadata").json()["outstanding"]
        )

        operation_update = client.put(
            f"/api/payout-operations/{operation.json()['id']}",
            json={
                "participant_id": participants[0]["id"],
                "operation_date": "2026-01-20",
                "allocations": [
                    {"accrual_id": first_accrual_id, "amount": "299.00"},
                    {"accrual_id": second_accrual_id, "amount": "299.50"},
                ],
            },
        )
        assert operation_update.status_code == 200
        work_records = {
            record["id"]: record for record in client.get("/api/works").json()
        }
        first_allocation = next(
            row
            for row in work_records[work["id"]]["allocations"]
            if row["participant_id"] == participants[0]["id"]
        )
        second_allocation = next(
            row
            for row in work_records[second_work.json()["id"]]["allocations"]
            if row["participant_id"] == participants[0]["id"]
        )
        assert first_allocation["due_cents"] == 101
        assert second_allocation["due_cents"] == 52
        assert first_allocation["amount_cents"] == 30001
        assert second_allocation["amount_cents"] == 30002
        assert first_allocation["calculated_amount_cents"] == 30000
        assert second_allocation["calculated_amount_cents"] == 30000

        balance_update = client.put(
            f"/api/participants/{participants[0]['id']}/accruals",
            json={
                "adjustments": [
                    {"accrual_id": first_accrual_id, "amount_cents": 29900},
                    {"accrual_id": second_accrual_id, "amount_cents": 29950},
                ]
            },
        )
        assert balance_update.status_code == 200
        work_records = {
            record["id"]: record for record in client.get("/api/works").json()
        }
        first_allocations = {
            row["participant_id"]: row
            for row in work_records[work["id"]]["allocations"]
        }
        second_allocations = {
            row["participant_id"]: row
            for row in work_records[second_work.json()["id"]]["allocations"]
        }
        assert first_allocations[participants[0]["id"]]["amount_cents"] == 29900
        assert (
            first_allocations[participants[0]["id"]]["calculated_amount_cents"] == 30000
        )
        assert first_allocations[participants[0]["id"]]["due_cents"] == 0
        assert first_allocations[participants[2]["id"]]["amount_cents"] == 30100
        assert (
            first_allocations[participants[2]["id"]]["calculated_amount_cents"] == 30000
        )
        assert second_allocations[participants[0]["id"]]["amount_cents"] == 29950
        assert (
            second_allocations[participants[0]["id"]]["calculated_amount_cents"]
            == 30000
        )
        assert second_allocations[participants[0]["id"]]["due_cents"] == 0
        assert second_allocations[participants[0]["id"]]["payout_paid_cents"] == 29950
        assert second_allocations[participants[2]["id"]]["amount_cents"] == 30050


def test_editing_payout_operation_back_to_calculation_zeros_original_balance(tmp_path):
    with make_client(tmp_path / "splitpay.sqlite3") as client:
        authenticate(client)
        _, participants, work = create_base_records(client)
        receipt = client.post(
            f"/api/works/{work['id']}/receipts",
            json={"record_date": "2026-01-15", "amount": "1000.00"},
        )
        assert receipt.status_code == 201
        work_record = client.get("/api/works").json()[0]
        accrual = next(
            row
            for row in work_record["allocations"]
            if row["participant_id"] == participants[0]["id"]
        )
        operation = client.post(
            "/api/payout-operations",
            json={
                "participant_id": participants[0]["id"],
                "operation_date": "2026-01-20",
                "allocations": [{"accrual_id": accrual["id"], "amount": "300.00"}],
            },
        )
        assert operation.status_code == 201

        overpaid = client.put(
            f"/api/payout-operations/{operation.json()['id']}",
            json={
                "participant_id": participants[0]["id"],
                "operation_date": "2026-01-20",
                "allocations": [{"accrual_id": accrual["id"], "amount": "300.50"}],
            },
        )
        assert overpaid.status_code == 200
        overpaid_allocation = next(
            row
            for row in client.get("/api/works").json()[0]["allocations"]
            if row["id"] == accrual["id"]
        )
        assert overpaid_allocation["due_cents"] == -50
        assert overpaid_allocation["payout_paid_cents"] == 30050

        corrected = client.put(
            f"/api/payout-operations/{operation.json()['id']}",
            json={
                "participant_id": participants[0]["id"],
                "operation_date": "2026-01-20",
                "allocations": [{"accrual_id": accrual["id"], "amount": "300.00"}],
            },
        )
        assert corrected.status_code == 200
        allocation = next(
            row
            for row in client.get("/api/works").json()[0]["allocations"]
            if row["id"] == accrual["id"]
        )
        operations = client.get("/api/payout-operations").json()
        assert len(operations) == 1
        assert operations[0]["id"] == operation.json()["id"]
        assert operations[0]["total_cents"] == 30000
        assert allocation["calculated_amount_cents"] == 30000
        assert allocation["amount_cents"] == 30000
        assert allocation["payout_paid_cents"] == 30000
        assert allocation["due_cents"] == 0
        assert allocation["payout_available_cents"] == 0


def test_accrual_editor_source_includes_projects_without_payable_balance(tmp_path):
    with make_client(tmp_path / "splitpay.sqlite3") as client:
        authenticate(client)
        first_project, participants, first_work = create_base_records(client)
        second_project = client.post("/api/projects", json={"name": "Второй проект"})
        second_work = client.post(
            "/api/works",
            json={
                "project_id": second_project.json()["id"],
                "title": "Вторая работа",
                "work_date": "2026-01-11",
                "amount": "1000.00",
                "deduction_percent": "10",
            },
        )
        assert second_work.status_code == 201
        assert (
            client.post(
                f"/api/works/{first_work['id']}/receipts",
                json={"record_date": "2026-01-15", "amount": "1000.00"},
            ).status_code
            == 201
        )

        works = client.get("/api/works").json()
        participant_accruals = [
            (work["project_id"], allocation)
            for work in works
            for allocation in work["allocations"]
            if allocation["participant_id"] == participants[0]["id"]
        ]
        assert {project_id for project_id, _ in participant_accruals} == {
            first_project["id"],
            second_project.json()["id"],
        }
        assert all(
            allocation["amount_cents"] == allocation["calculated_amount_cents"]
            for _, allocation in participant_accruals
        )
        second_project_allocation = next(
            allocation
            for project_id, allocation in participant_accruals
            if project_id == second_project.json()["id"]
        )
        assert second_project_allocation["payout_available_cents"] == 0
        assert {
            row["project_id"]
            for row in client.get("/api/metadata").json()["outstanding"]
            if row["participant_id"] == participants[0]["id"]
        } == {first_project["id"]}


def test_payouts_only_use_received_money_and_lead_share_closes_automatically(tmp_path):
    with make_client(tmp_path / "splitpay.sqlite3") as client:
        authenticate(client)
        _, participants, work = create_base_records(client)
        work_record = client.get("/api/works").json()[0]
        assert all(
            allocation["payout_available_cents"] == 0
            for allocation in work_record["allocations"]
        )
        assert client.get("/api/metadata").json()["outstanding"] == []
        assert (
            client.get("/api/dashboard").json()["totals"]["payout_available_cents"] == 0
        )
        assert all(
            participant["status"] == "paid"
            for participant in client.get("/api/dashboard").json()["participants"]
        )
        lead_accrual = next(
            row
            for row in work_record["allocations"]
            if row["participant_id"] == participants[2]["id"]
        )
        payout = client.post(
            "/api/payout-operations",
            json={
                "participant_id": participants[2]["id"],
                "operation_date": "2026-02-01",
                "allocations": [{"accrual_id": lead_accrual["id"], "amount": "100.00"}],
            },
        )
        assert payout.status_code == 422
        assert "только после поступления" in payout.json()["detail"]
        assert client.get("/api/payout-operations").json() == []

        receipt = client.post(
            f"/api/works/{work['id']}/receipts",
            json={"record_date": "2026-02-02", "amount": "500.00"},
        )
        assert receipt.status_code == 201
        allocations = {
            row["participant_id"]: row
            for row in client.get("/api/works").json()[0]["allocations"]
        }
        assert allocations[participants[2]["id"]]["receipt_paid_cents"] == 15000
        assert allocations[participants[2]["id"]]["payout_available_cents"] == 0
        assert allocations[participants[0]["id"]]["payout_available_cents"] == 15000
        assert allocations[participants[1]["id"]]["payout_available_cents"] == 15000
        assert len(client.get("/api/metadata").json()["outstanding"]) == 2
        assert (
            client.get("/api/dashboard").json()["totals"]["payout_available_cents"]
            == 30000
        )
        dashboard_participants = {
            participant["id"]: participant
            for participant in client.get("/api/dashboard").json()["participants"]
        }
        assert dashboard_participants[participants[2]["id"]]["status"] == "paid"
        assert dashboard_participants[participants[0]["id"]]["status"] == "partial"

        lead_payout_after_receipt = client.post(
            "/api/payout-operations",
            json={
                "participant_id": participants[2]["id"],
                "operation_date": "2026-02-03",
                "allocations": [
                    {
                        "accrual_id": allocations[participants[2]["id"]]["id"],
                        "amount": "1.00",
                    }
                ],
            },
        )
        assert lead_payout_after_receipt.status_code == 422

        too_large = client.post(
            "/api/payout-operations",
            json={
                "participant_id": participants[0]["id"],
                "operation_date": "2026-02-03",
                "allocations": [
                    {
                        "accrual_id": allocations[participants[0]["id"]]["id"],
                        "amount": "150.01",
                    }
                ],
            },
        )
        assert too_large.status_code == 422

        payout = client.post(
            "/api/payout-operations",
            json={
                "participant_id": participants[0]["id"],
                "operation_date": "2026-02-03",
                "allocations": [
                    {
                        "accrual_id": allocations[participants[0]["id"]]["id"],
                        "amount": "150.00",
                    }
                ],
            },
        )
        assert payout.status_code == 201
        updated = {
            row["participant_id"]: row
            for row in client.get("/api/works").json()[0]["allocations"]
        }
        assert updated[participants[0]["id"]]["payout_available_cents"] == 0
        assert updated[participants[1]["id"]]["payout_available_cents"] == 15000
        assert len(client.get("/api/metadata").json()["outstanding"]) == 1
        dashboard_participants = {
            participant["id"]: participant
            for participant in client.get("/api/dashboard").json()["participants"]
        }
        assert dashboard_participants[participants[0]["id"]]["status"] == "paid"


def test_actual_payout_and_all_closures_are_reported_separately(tmp_path):
    with make_client(tmp_path / "splitpay.sqlite3") as client:
        authenticate(client)
        _, participants, work = create_base_records(client)
        receipt = client.post(
            f"/api/works/{work['id']}/receipts",
            json={"record_date": "2026-01-15", "amount": "1000.00"},
        )
        assert receipt.status_code == 201
        accrual = next(
            row
            for row in client.get("/api/works").json()[0]["allocations"]
            if row["participant_id"] == participants[0]["id"]
        )
        payout = client.post(
            "/api/payout-operations",
            json={
                "participant_id": participants[0]["id"],
                "operation_date": "2026-01-20",
                "allocations": [{"accrual_id": accrual["id"], "amount": "100.00"}],
            },
        )
        assert payout.status_code == 201

        work_record = client.get("/api/works").json()[0]
        assert work_record["paid_cents"] == 40000
        assert work_record["payout_paid_cents"] == 10000

        participants_by_id = {
            row["id"]: row
            for row in client.get("/api/dashboard").json()["participants"]
        }
        assert participants_by_id[participants[0]["id"]]["payout_paid_cents"] == 10000
        assert participants_by_id[participants[2]["id"]]["payout_paid_cents"] == 0
        assert participants_by_id[participants[2]["id"]]["paid_cents"] == 30000


def test_duplicate_project_names_and_invalid_percent_do_not_write_records(tmp_path):
    with make_client(tmp_path / "splitpay.sqlite3") as client:
        authenticate(client)
        project, _, work = create_base_records(client)
        duplicate = client.post("/api/projects", json={"name": "пример проекта"})
        assert duplicate.status_code == 409
        invalid = client.post(
            "/api/works",
            json={
                "project_id": project["id"],
                "title": "Недопустимый процент",
                "work_date": "2026-03-01",
                "amount": "100.00",
                "deduction_percent": "12.345",
            },
        )
        assert invalid.status_code == 422
        records = client.get("/api/works").json()
        assert len(records) == 1
        assert records[0]["id"] == work["id"]


def test_project_status_can_be_toggled_without_losing_project_data(tmp_path):
    with make_client(tmp_path / "splitpay.sqlite3") as client:
        authenticate(client)
        project = client.post("/api/projects", json={"name": "Текущий проект"})
        assert project.status_code == 201
        project_id = project.json()["id"]
        assert project.json()["status"] == "active"
        assert client.get("/api/metadata").json()["projects"][0]["status"] == "active"

        archived = client.patch(
            f"/api/projects/{project_id}/status", json={"status": "archived"}
        )
        assert archived.status_code == 200
        assert archived.json() == {"id": project_id, "status": "archived"}
        assert client.get("/api/metadata").json()["projects"][0]["status"] == "archived"

        invalid = client.patch(
            f"/api/projects/{project_id}/status", json={"status": "deleted"}
        )
        assert invalid.status_code == 422
        reactivated = client.patch(
            f"/api/projects/{project_id}/status", json={"status": "active"}
        )
        assert reactivated.status_code == 200
        assert client.get("/api/metadata").json()["projects"][0]["status"] == "active"


def test_schema_v5_migration_preserves_projects_as_active(tmp_path):
    database_path = tmp_path / "schema-v5.sqlite3"
    initialize(database_path)
    with connect(database_path) as connection:
        connection.execute(
            "INSERT INTO projects (id, name, name_key) VALUES (1, 'Старый проект', 'старый проект')"
        )
        connection.execute("ALTER TABLE projects DROP COLUMN status")
        connection.execute("PRAGMA user_version = 5")

    with make_client(database_path) as client:
        authenticate(client)
        projects = client.get("/api/metadata").json()["projects"]
        assert projects == [{"id": 1, "name": "Старый проект", "status": "active"}]


def test_schema_v6_migration_preserves_actual_and_restores_calculated_accruals(
    tmp_path,
):
    database_path = tmp_path / "schema-v6.sqlite3"
    initialize(database_path)
    with connect(database_path) as connection:
        connection.execute(
            "INSERT INTO projects (id, name, name_key) VALUES (1, 'Проект', 'проект')"
        )
        connection.executemany(
            """INSERT INTO participants
               (id, name, name_key, is_calculation_lead) VALUES (?, ?, ?, ?)""",
            [
                (1, "Участник 1", "участник 1", 0),
                (2, "Участник 2", "участник 2", 0),
                (3, "Участник 3", "участник 3", 1),
            ],
        )
        connection.execute(
            """INSERT INTO works
               (id, project_id, calculation_lead_id, title, work_date,
                amount_cents, deduction_basis_points, deduction_cents,
                distribution_mode)
               VALUES (1, 1, 3, 'Расчёт', '2026-12-01', 32000000, 600, 1920000, 'equal')"""
        )
        connection.executemany(
            """INSERT INTO accruals
               (work_id, participant_id, amount_cents, calculated_amount_cents)
               VALUES (1, ?, ?, ?)""",
            [
                (1, 10026700, 10026700),
                (2, 10026600, 10026600),
                (3, 10026700, 10026700),
            ],
        )
        connection.execute("ALTER TABLE accruals DROP COLUMN calculated_amount_cents")
        connection.execute("PRAGMA user_version = 6")

    with make_client(database_path) as client:
        authenticate(client)
        work = client.get("/api/works").json()[0]
        allocations = {row["participant_id"]: row for row in work["allocations"]}
        assert {
            participant_id: row["amount_cents"]
            for participant_id, row in allocations.items()
        } == {
            1: 10026700,
            2: 10026600,
            3: 10026700,
        }
        assert {
            participant_id: row["calculated_amount_cents"]
            for participant_id, row in allocations.items()
        } == {
            1: 10026600,
            2: 10026600,
            3: 10026800,
        }

    with connect(database_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == 8


def test_date_range_validation_and_project_filter(tmp_path):
    with make_client(tmp_path / "splitpay.sqlite3") as client:
        authenticate(client)
        project, _, _ = create_base_records(client)
        other_project = client.post(
            "/api/projects", json={"name": "Другой проект"}
        ).json()

        reversed_period = client.get(
            "/api/dashboard",
            params={"from_date": "2026-02-01", "to_date": "2026-01-01"},
        )
        assert reversed_period.status_code == 422

        other_summary = client.get(
            "/api/dashboard", params={"project_id": other_project["id"]}
        ).json()
        assert other_summary["totals"]["accrued_cents"] == 0
        assert (
            client.get("/api/dashboard", params={"project_id": project["id"]}).json()[
                "totals"
            ]["accrued_cents"]
            == 90000
        )


def test_dashboard_shows_lead_closure_from_funded_amount_after_other_payouts(tmp_path):
    with make_client(tmp_path / "splitpay.sqlite3") as client:
        authenticate(client)
        project, participants, work = create_base_records(client)
        receipt = client.post(
            f"/api/works/{work['id']}/receipts",
            json={"record_date": "2026-01-15", "amount": "1000.00"},
        )
        assert receipt.status_code == 201

        work_record = next(
            row for row in client.get("/api/works").json() if row["id"] == work["id"]
        )
        operations = []
        for participant in participants[:2]:
            accrual = next(
                row
                for row in work_record["allocations"]
                if row["participant_id"] == participant["id"]
            )
            operation = client.post(
                "/api/payout-operations",
                json={
                    "participant_id": participant["id"],
                    "operation_date": "2026-01-20",
                    "allocations": [{"accrual_id": accrual["id"], "amount": "200.00"}],
                },
            )
            assert operation.status_code == 201
            operations.append(operation.json())

        response = client.get(
            "/api/dashboard",
            params={
                "from_date": "2026-01-01",
                "to_date": "2026-01-31",
                "project_id": project["id"],
            },
        )
        assert response.status_code == 200
        summaries = {row["id"]: row for row in response.json()["participants"]}
        lead = summaries[participants[2]["id"]]
        assert lead["accrued_cents"] == 30000
        assert lead["payout_paid_cents"] == 0
        assert lead["paid_cents"] == 30000
        assert summaries[participants[0]["id"]]["paid_cents"] == 20000
        assert summaries[participants[1]["id"]]["paid_cents"] == 20000
        assert (
            "formatMoney(participant.paid_cents)" in client.get("/static/app.js").text
        )
        assert (
            sum(row["paid_cents"] for row in summaries.values())
            == response.json()["totals"]["paid_cents"]
        )

        voided = client.post(
            f"/api/payout-operations/{operations[0]['id']}/void",
            json={"reason": "Исправление банковской операции"},
        )
        assert voided.status_code == 200
        updated = client.get(
            "/api/dashboard",
            params={
                "from_date": "2026-01-01",
                "to_date": "2026-01-31",
                "project_id": project["id"],
            },
        )
        updated_summaries = {row["id"]: row for row in updated.json()["participants"]}
        assert updated_summaries[participants[2]["id"]]["paid_cents"] == 30000
        assert updated_summaries[participants[0]["id"]]["paid_cents"] == 0


def test_project_overview_highlights_both_amounts_only_when_fully_paid(tmp_path):
    with make_client(tmp_path / "splitpay.sqlite3") as client:
        script = client.get("/static/app.js").text

        assert "project.accrued > 0 && project.paid >= project.accrued" in script
        assert script.count('<td class="money-cell ${fullyPaidClass}">') == 2


def test_lead_avatar_uses_role_badge_colors_on_every_page(tmp_path):
    with make_client(tmp_path / "splitpay.sqlite3") as client:
        script = client.get("/static/app.js").text
        styles = client.get("/static/styles.css").text

        assert script.count("participantAvatarClass(participant.id)") == 3
        assert ".avatar-lead { color: #795c25; background: #f3e5c4; }" in styles


def test_schema_v2_migration_preserves_data_and_restores_metadata_api(tmp_path):
    database_path = tmp_path / "legacy.sqlite3"
    initialize(database_path)
    with connect(database_path) as connection:
        connection.execute("DROP INDEX participants_single_calculation_lead_idx")
        connection.execute("ALTER TABLE participants DROP COLUMN is_calculation_lead")
        connection.execute("ALTER TABLE works DROP COLUMN calculation_lead_id")
        connection.execute("ALTER TABLE works DROP COLUMN voided_at")
        connection.execute("ALTER TABLE works DROP COLUMN void_reason")
        connection.execute(
            "INSERT INTO projects (id, name, name_key) VALUES (1, 'Проект', 'проект')"
        )
        connection.executemany(
            "INSERT INTO participants (id, name, name_key) VALUES (?, ?, ?)",
            [(1, "Анна", "анна"), (2, "Борис", "борис"), (3, "Вера", "вера")],
        )
        connection.execute(
            """INSERT INTO works
               (id, project_id, title, work_date, amount_cents, deduction_basis_points,
                deduction_cents, distribution_mode)
               VALUES (1, 1, 'Старая работа', '2026-01-01', 10000, 0, 0, 'manual')"""
        )
        connection.execute("PRAGMA user_version = 2")

    with connect(database_path) as connection:
        with pytest.raises(sqlite3.OperationalError, match="is_calculation_lead"):
            metadata(connection)
        with pytest.raises(sqlite3.OperationalError, match="calculation_lead_id"):
            work_list(connection)

    with make_client(database_path) as client:
        authenticate(client)
        restored_metadata = client.get("/api/metadata")
        assert restored_metadata.status_code == 200
        assert len(restored_metadata.json()["projects"]) == 1
        assert restored_metadata.json()["projects"][0]["status"] == "active"
        assert len(restored_metadata.json()["participants"]) == 3
        assert client.get("/api/works").status_code == 200
        assert client.get("/api/works").json()[0]["title"] == "Старая работа"
        assert client.get("/api/dashboard").status_code == 200

    with connect(database_path) as connection:
        work = connection.execute(
            "SELECT amount_cents, deduction_basis_points, deduction_cents, distribution_mode FROM works WHERE id = 1"
        ).fetchone()
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        lead_count = connection.execute(
            "SELECT COUNT(*) FROM participants WHERE is_calculation_lead = 1"
        ).fetchone()[0]
    assert dict(work) == {
        "amount_cents": 10000,
        "deduction_basis_points": 0,
        "deduction_cents": 0,
        "distribution_mode": "manual",
    }
    assert version == 8
    assert lead_count == 0


def test_schema_v3_missing_void_fields_migrates_before_api_reads(tmp_path):
    database_path = tmp_path / "schema-v3.sqlite3"
    initialize(database_path)
    with connect(database_path) as connection:
        connection.execute("ALTER TABLE works DROP COLUMN voided_at")
        connection.execute("ALTER TABLE works DROP COLUMN void_reason")
        connection.execute(
            "INSERT INTO projects (id, name, name_key) VALUES (1, 'Проект', 'проект')"
        )
        connection.executemany(
            """INSERT INTO participants
               (id, name, name_key, is_calculation_lead) VALUES (?, ?, ?, ?)""",
            [
                (1, "Анна", "анна", 0),
                (2, "Борис", "борис", 0),
                (3, "Вера", "вера", 1),
            ],
        )
        connection.execute(
            """INSERT INTO works
               (id, project_id, title, work_date, amount_cents, deduction_basis_points,
                deduction_cents, distribution_mode, calculation_lead_id)
               VALUES (1, 1, 'Расчёт', '2026-01-01', 10000, 0, 0, 'equal', 3)"""
        )
        connection.execute(
            """INSERT INTO accruals
               (work_id, participant_id, amount_cents, calculated_amount_cents)
               VALUES (1, 3, 10000, 10000)"""
        )
        connection.execute("PRAGMA user_version = 3")

    with (
        connect(database_path) as connection,
        pytest.raises(sqlite3.OperationalError, match="voided_at"),
    ):
        metadata(connection)

    with make_client(database_path) as client:
        authenticate(client)
        assert client.get("/api/metadata").status_code == 200
        assert client.get("/api/works").status_code == 200
        assert client.get("/api/dashboard").status_code == 200


def test_schema_v4_migration_restores_matching_lead_snapshots_and_receipt_closures(
    tmp_path,
):
    database_path = tmp_path / "schema-v4.sqlite3"
    initialize(database_path)
    with connect(database_path) as connection:
        connection.executemany(
            "INSERT INTO projects (id, name, name_key) VALUES (?, ?, ?)",
            [(1, "Проект", "проект")],
        )
        connection.executemany(
            """INSERT INTO participants
               (id, name, name_key, is_calculation_lead) VALUES (?, ?, ?, ?)""",
            [(1, "Анна", "анна", 0), (2, "Борис", "борис", 0), (3, "Вера", "вера", 1)],
        )
        connection.executemany(
            """INSERT INTO works
               (id, project_id, title, work_date, amount_cents,
                deduction_basis_points, deduction_cents, distribution_mode)
               VALUES (?, 1, ?, '2026-01-01', ?, 1000, ?, 'equal')""",
            [
                (1, "Подходящее распределение", 100000, 10000),
                (2, "Другое распределение", 10000, 0),
            ],
        )
        connection.executemany(
            """INSERT INTO accruals
               (work_id, participant_id, amount_cents, calculated_amount_cents)
               VALUES (?, ?, ?, ?)""",
            [
                (1, 1, 30000, 30000),
                (1, 2, 30000, 30000),
                (1, 3, 30000, 30000),
                (2, 1, 3400, 3400),
                (2, 2, 3300, 3300),
                (2, 3, 3300, 3300),
            ],
        )
        connection.execute(
            """INSERT INTO receipts (id, work_id, receipt_date, amount_cents)
               VALUES (1, 1, '2026-01-15', 50000)"""
        )
        connection.execute(
            """INSERT INTO receipts (id, work_id, receipt_date, amount_cents)
               VALUES (2, 2, '2026-01-15', 10000)"""
        )
        connection.execute("PRAGMA user_version = 4")

    with make_client(database_path) as client:
        authenticate(client)
        work_rows = {row["id"]: row for row in client.get("/api/works").json()}
        assert work_rows[1]["calculation_lead_id"] == 3
        restored_lead = next(
            row for row in work_rows[1]["allocations"] if row["participant_id"] == 3
        )
        assert restored_lead["receipt_paid_cents"] == 15000
        assert work_rows[1]["receipts"][0]["lead_paid_cents"] == 15000
        assert work_rows[2]["calculation_lead_id"] is None
        assert work_rows[2]["receipts"][0]["lead_paid_cents"] == 0


def test_app_uses_forwarded_identity_when_authentication_is_required(
    monkeypatch, tmp_path
):
    monkeypatch.setenv("SPLITPAY_AUTH_REQUIRED", "true")
    monkeypatch.setenv("SPLITPAY_DATABASE_PATH", str(tmp_path / "configured.sqlite3"))
    with TestClient(create_app()) as client:
        assert client.get("/api/metadata").status_code == 401
        response = client.get(
            "/api/metadata", headers={"X-Forwarded-Email": "person@example.invalid"}
        )
        assert response.status_code == 200
        assert (
            client.post("/api/session", json={"password": "unused"}).status_code == 405
        )


def test_sqlite_connection_can_be_closed_from_request_cleanup_thread(tmp_path):
    connection = connect(tmp_path / "thread-cleanup.sqlite3")
    errors = []

    def close_connection():
        try:
            connection.close()
        except sqlite3.Error as error:
            errors.append(error)

    cleanup_thread = Thread(target=close_connection)
    cleanup_thread.start()
    cleanup_thread.join()
    assert not errors


def test_api_validation_error_releases_database_connection(tmp_path):
    with make_client(tmp_path / "validation.sqlite3") as client:
        authenticate(client)
        project = client.post("/api/projects", json={"name": "Первый проект"})
        assert project.status_code == 201
        duplicate = client.post("/api/projects", json={"name": "Первый проект"})
        assert duplicate.status_code == 409
        assert client.get("/api/metadata").status_code == 200


def test_records_are_editable_and_payouts_are_grouped_per_participant(tmp_path):
    with make_client(tmp_path / "editable-records.sqlite3") as client:
        authenticate(client)
        first_project = client.post("/api/projects", json={"name": "Проект А"})
        second_project = client.post("/api/projects", json={"name": "Проект Б"})
        assert first_project.status_code == second_project.status_code == 201
        participants = add_team(client)
        first_work = client.post(
            "/api/works",
            json={
                "project_id": first_project.json()["id"],
                "title": "Работа А",
                "reference": "СЧ-А",
                "work_date": "2026-01-10",
                "amount": "1000.00",
                "deduction_percent": "10",
            },
        )
        second_work = client.post(
            "/api/works",
            json={
                "project_id": second_project.json()["id"],
                "title": "Работа Б",
                "reference": "СЧ-Б",
                "work_date": "2026-01-11",
                "amount": "500.00",
                "deduction_percent": "0",
            },
        )
        assert first_work.status_code == second_work.status_code == 201
        work_rows = {row["id"]: row for row in client.get("/api/works").json()}
        receipt = client.post(
            f"/api/works/{first_work.json()['id']}/receipts",
            json={"record_date": "2026-01-15", "amount": "200.00"},
        )
        assert receipt.status_code == 201
        receipt_edit = client.put(
            f"/api/receipts/{receipt.json()['id']}",
            json={
                "work_id": second_work.json()["id"],
                "record_date": "2026-01-16",
                "amount": "300.00",
                "reference": "Перенесено на другой счёт",
            },
        )
        assert receipt_edit.status_code == 200
        first_receipt = client.post(
            f"/api/works/{first_work.json()['id']}/receipts",
            json={"record_date": "2026-01-17", "amount": "500.00"},
        )
        assert first_receipt.status_code == 201
        work_rows = {row["id"]: row for row in client.get("/api/works").json()}
        assert work_rows[first_work.json()["id"]]["received_cents"] == 50000
        assert work_rows[second_work.json()["id"]]["received_cents"] == 30000

        first_accrual = next(
            row
            for row in work_rows[first_work.json()["id"]]["allocations"]
            if row["participant_id"] == participants[0]["id"]
        )
        second_accrual = next(
            row
            for row in work_rows[second_work.json()["id"]]["allocations"]
            if row["participant_id"] == participants[0]["id"]
        )
        payout = client.post(
            "/api/payout-operations",
            json={
                "participant_id": participants[0]["id"],
                "operation_date": "2026-01-20",
                "reference": "Одна выплата по двум проектам",
                "allocations": [
                    {"accrual_id": first_accrual["id"], "amount": "100.00"},
                    {"accrual_id": second_accrual["id"], "amount": "50.00"},
                ],
            },
        )
        assert payout.status_code == 201
        operation = client.get(f"/api/payout-operations/{payout.json()['id']}").json()
        assert operation["participant_id"] == participants[0]["id"]
        assert len(operation["allocations"]) == 2
        payout_summary = client.get("/api/payout-operations").json()[0]
        assert payout_summary["total_cents"] == 15000
        assert payout_summary["participants"][0]["total_cents"] == 15000
        assert len(payout_summary["participants"][0]["projects"]) == 2

        mismatched_payout = client.post(
            "/api/payout-operations",
            json={
                "participant_id": participants[0]["id"],
                "operation_date": "2026-01-21",
                "allocations": [
                    {
                        "accrual_id": next(
                            row["id"]
                            for row in work_rows[first_work.json()["id"]]["allocations"]
                            if row["participant_id"] == participants[1]["id"]
                        ),
                        "amount": "1.00",
                    }
                ],
            },
        )
        assert mismatched_payout.status_code == 422
        assert len(client.get("/api/payout-operations").json()) == 1
        assert client.get("/api/works").status_code == 200

        rejected_work_edit = client.put(
            f"/api/works/{first_work.json()['id']}",
            json={
                "project_id": first_project.json()["id"],
                "title": "Слишком маленькая сумма",
                "reference": "СЧ-А",
                "work_date": "2026-01-10",
                "amount": "300.00",
                "deduction_percent": "10",
            },
        )
        assert rejected_work_edit.status_code == 422
        work_after_rejection = next(
            row
            for row in client.get("/api/works").json()
            if row["id"] == first_work.json()["id"]
        )
        assert work_after_rejection["amount_cents"] == 100000

        work_edit = client.put(
            f"/api/works/{first_work.json()['id']}",
            json={
                "project_id": first_project.json()["id"],
                "title": "Работа А исправлена",
                "reference": "СЧ-А-ИСП",
                "work_date": "2026-01-12",
                "amount": "1200.00",
                "deduction_percent": "10",
            },
        )
        assert work_edit.status_code == 200
        work_after_edit = next(
            row
            for row in client.get("/api/works").json()
            if row["id"] == first_work.json()["id"]
        )
        assert work_after_edit["title"] == "Работа А исправлена"
        assert work_after_edit["amount_cents"] == 120000

        renamed_project = client.put(
            f"/api/projects/{first_project.json()['id']}",
            json={"name": "Проект А исправлен"},
        )
        assert renamed_project.status_code == 200
        duplicate_project_name = client.put(
            f"/api/projects/{second_project.json()['id']}",
            json={"name": "Проект А исправлен"},
        )
        assert duplicate_project_name.status_code == 409
        renamed_participant = client.put(
            f"/api/participants/{participants[0]['id']}",
            json={"name": "Имя исправлено"},
        )
        assert renamed_participant.status_code == 200
        duplicate_participant_name = client.put(
            f"/api/participants/{participants[1]['id']}",
            json={"name": "Имя исправлено"},
        )
        assert duplicate_participant_name.status_code == 409
        edited_summary = client.get("/api/payout-operations").json()[0]
        assert edited_summary["participants"][0]["name"] == "Имя исправлено"
        assert "Проект А исправлен" in {
            project["name"] for project in edited_summary["projects"]
        }
