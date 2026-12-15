"""
Test /runs endpoint
"""

import datetime
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest
from botocore.exceptions import NoCredentialsError
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from core.security import hash_password
from api.runs.models import SequencingRun, RunStatus
from tests.conftest import persist_user


@pytest.fixture(name="test_user")
def test_user_fixture(session: Session):
    """
    The authenticated fixture user, as a row.

    conftest persists `testuser` for the `client` fixture, so this has to return
    that same row rather than inserting a second one: username is unique, and a
    duplicate would also mean the job under test was attributed to a user the
    request was not actually made as.
    """
    user = persist_user(session, "testuser")
    user.hashed_password = hash_password("TestPassword123")
    user.full_name = "Test User"
    session.add(user)
    session.commit()
    session.refresh(user)
    return user


###############################################################################
# Test POST /api/v1/runs
###############################################################################
def test_add_run(client: TestClient):
    """
    Test that we can add a run to the database,
    and that the run_id field is correctly stored and returned,
    even if it contains the flowcell id as a substring.
    """

    new_run = {
        "run_id": "THIS_IS_A_TEST_RUN_ID",
        "run_date": "2019-01-10",
        "machine_id": "MACHINE123",
        "run_number": "0001",
        "flowcell_id": "FLOWCELL123",
        "experiment_name": "Test Experiment",
        "run_folder_uri": "s3://bucket/path/to/run",
        "status": RunStatus.READY,
    }

    # Test
    response = client.post("/api/v1/runs", json=new_run)

    # Check that the run was added
    assert response.status_code == 201
    data = response.json()
    assert data["run_id"] == "THIS_IS_A_TEST_RUN_ID"
    assert data["run_date"] == "2019-01-10"
    assert data["machine_id"] == "MACHINE123"
    assert data["run_number"] == "1"
    assert data["flowcell_id"] == "FLOWCELL123"
    assert data["experiment_name"] == "Test Experiment"
    assert data["run_folder_uri"] == "s3://bucket/path/to/run"
    assert data["status"] == RunStatus.READY.value


def test_add_run_with_empty_run_time(client: TestClient):
    """Test that adding a run with an empty run_time stores None."""
    # Add a run with empty run_time string
    new_run = {
        "run_id": "TEST_RUN_WITH_EMPTY_RUN_TIME",
        "run_date": "2019-01-10",
        "machine_id": "MACHINE123",
        "run_number": "2",
        "flowcell_id": "FLOWCELL123",
        "experiment_name": "Test Experiment",
        "run_folder_uri": "s3://bucket/path/to/run",
        "status": RunStatus.READY,
        "run_time": "",
    }

    # Test
    response = client.post("/api/v1/runs", json=new_run)

    # Check that the run was added and run_time is set to None
    assert response.status_code == 201
    data = response.json()
    assert data["run_time"] is None
    assert data["run_id"] == "TEST_RUN_WITH_EMPTY_RUN_TIME"


def test_add_run_with_invalid_run_time(client: TestClient):
    """Test that we cannot add a run with an invalid run_time field"""
    # Try to add a run with an invalid run_time field
    new_run = {
        "run_id": "TEST_RUN_WITH_INVALID_RUN_TIME",
        "run_date": "2019-01-10",
        "machine_id": "MACHINE123",
        "run_number": "3",
        "flowcell_id": "FLOWCELL123",
        "experiment_name": "Test Experiment",
        "run_folder_uri": "s3://bucket/path/to/run",
        "status": RunStatus.READY,
        "run_time": "invalid_time_format",
    }
    response = client.post("/api/v1/runs", json=new_run)
    assert response.status_code == 422


def test_add_run_with_ont_style_barcode(client: TestClient):
    """Test that a run with an ONT-style run_id (including run_time) is stored correctly."""
    # Add a run with valid run_time field - ONT style barcode
    new_run = {
        "run_id": "20190110_1230_MACHINE-123_FLOWCELL123_04abcd",
        "run_date": "2019-01-10",
        "machine_id": "MACHINE-123",
        "run_number": "04abcd",
        "flowcell_id": "FLOWCELL123",
        "experiment_name": "Test Experiment",
        "run_folder_uri": "s3://bucket/path/to/run",
        "status": RunStatus.READY,
        "run_time": "1230",
    }
    response = client.post("/api/v1/runs", json=new_run)
    assert response.status_code == 201
    data = response.json()
    assert data["run_id"] == "20190110_1230_MACHINE-123_FLOWCELL123_04abcd"


def test_add_run_with_invalid_ont_style_barcode(client: TestClient):
    """Test that we cannot add a run with an ONT style barcode if the run_time field is invalid"""
    # Add a run with an invalid run_time
    new_run = {
        "run_id": "TEST_RUN_WITH_INVALID_RUN_TIME_2",
        "run_date": "2019-01-10",
        "machine_id": "MACHINE123",
        "run_number": "4",
        "flowcell_id": "FLOWCELL123",
        "experiment_name": "Test Experiment",
        "run_folder_uri": "s3://bucket/path/to/run",
        "status": RunStatus.READY,
        "run_time": "5678",
    }
    response = client.post("/api/v1/runs", json=new_run)
    assert response.status_code == 422


def test_add_run_with_two_flow_cells(client: TestClient):
    """
    A run on a kit with two flow cells reports both serial numbers in
    RunInfo.xml's single <Flowcell> element, joined by an underscore. That is
    27 characters, and it has to be accepted and returned unchanged.
    """
    run_id = "20261210_SH01335_0025_ASC2335918-SC3"
    flowcell_id = "BXE17325-2410_BXE17325-0619"
    new_run = {
        "run_id": run_id,
        "run_date": "2026-12-10",
        "machine_id": "SH01335",
        "run_number": "25",
        "flowcell_id": flowcell_id,
        "status": RunStatus.IN_PROGRESS,
    }

    response = client.post("/api/v1/runs", json=new_run)
    assert response.status_code == 201
    assert response.json()["flowcell_id"] == flowcell_id

    response = client.get(f"/api/v1/runs/{run_id}")
    assert response.status_code == 200
    assert response.json()["flowcell_id"] == flowcell_id


def test_flowcell_id_column_holds_two_flow_cells():
    """
    The test database is SQLite, which does not enforce VARCHAR lengths, so the
    test above cannot notice the column being too narrow. Pin the declared
    width instead: the production database does enforce it.
    """
    column = SequencingRun.__table__.c.flowcell_id
    assert column.type.length >= len("BXE17325-2410_BXE17325-0619")


@pytest.mark.parametrize(
    "field, limit",
    [
        ("run_id", 255),
        ("machine_id", 25),
        ("run_number", 50),
        ("flowcell_id", 255),
        ("experiment_name", 255),
        ("run_folder_uri", 255),
    ],
)
def test_add_run_rejects_values_longer_than_the_column(
    client: TestClient, field: str, limit: int
):
    """
    A value the database could not store is refused with a 422 that names the
    field, instead of failing on insert.
    """
    new_run = {
        "run_id": "TEST_RUN_WITH_OVERLONG_FIELD",
        "run_date": "2019-01-10",
        "machine_id": "MACHINE123",
        "run_number": "5",
        "flowcell_id": "FLOWCELL123",
        "experiment_name": "Test Experiment",
        "run_folder_uri": "s3://bucket/path/to/run",
        "status": RunStatus.READY,
    }
    new_run[field] = "X" * (limit + 1)

    response = client.post("/api/v1/runs", json=new_run)
    assert response.status_code == 422
    assert [field] == [error["field"] for error in response.json()["errors"]]

    # At the limit it is accepted.
    new_run[field] = "1" * limit
    response = client.post("/api/v1/runs", json=new_run)
    assert response.status_code == 201


###############################################################################
# Test GET /api/v1/runs
###############################################################################
def test_get_runs_no_data(client: TestClient, session: Session):
    """Test that we can get all runs"""
    # Test GET /runs returns no runs, this also ensure we are using the test db
    response = client.get("/api/v1/runs")
    assert response.status_code == 200
    assert response.json() == {
        "data": [],
        "total_items": 0,
        "total_pages": 0,
        "current_page": 1,
        "per_page": 20,
        "has_next": False,
        "has_prev": False,
    }


def test_get_runs_with_data(client: TestClient, session: Session):
    # Add a run to the database
    new_run = SequencingRun(
        id=uuid4(),
        run_id="190110_MACHINE123_0001_FLOWCELL123",
        run_date=datetime.date(2019, 1, 10),
        machine_id="MACHINE123",
        run_number="1",
        flowcell_id="FLOWCELL123",
        experiment_name="Test Experiment",
        run_folder_uri="/dir/path/to/run",
        status=RunStatus.READY,
    )
    session.add(new_run)
    session.commit()

    # Test GET /runs returns the run.
    response = client.get("/api/v1/runs")

    assert response.status_code == 200
    data = response.json()
    assert data["total_items"] == 1
    assert data["data"][0]["machine_id"] == "MACHINE123"
    assert data["data"][0]["run_number"] == "1"
    assert data["data"][0]["flowcell_id"] == "FLOWCELL123"
    assert data["data"][0]["experiment_name"] == "Test Experiment"
    assert data["data"][0]["run_folder_uri"] == "/dir/path/to/run"
    assert data["data"][0]["status"] == RunStatus.READY.value
    assert data["data"][0]["run_id"] == "190110_MACHINE123_0001_FLOWCELL123"


def test_get_non_existent_run(client: TestClient):
    """Test that we get the correct response when the run does not exist"""
    run_id = "190110_MACHINE123_1_FLOWCELL123"
    response = client.get(f"/api/v1/runs/{run_id}")
    assert response.status_code == 404
    data = response.json()
    assert data["detail"] == f"Run with ID {run_id} not found"


def test_get_runs_ont(client: TestClient, session: Session):
    """Test that we can get ONT runs"""
    # Add a run to the database
    new_run = SequencingRun(
        id=uuid4(),
        run_id="20190110_1230_MACHINE123_FLOWCELL123_0012efg",
        run_date=datetime.date(2019, 1, 10),
        machine_id="MACHINE123",
        run_number="0012efg",
        flowcell_id="FLOWCELL123",
        experiment_name="Test Experiment",
        run_folder_uri="/dir/path/to/run",
        status=RunStatus.READY,
        run_time="1230",
    )
    session.add(new_run)
    session.commit()

    # Test get runs
    response = client.get("/api/v1/runs")
    assert response.status_code == 200
    data = response.json()
    assert data["total_items"] == 1
    assert data["data"][0]["machine_id"] == "MACHINE123"
    assert data["data"][0]["run_number"] == "0012efg"
    assert data["data"][0]["flowcell_id"] == "FLOWCELL123"
    assert data["data"][0]["experiment_name"] == "Test Experiment"
    assert data["data"][0]["run_folder_uri"] == "/dir/path/to/run"
    assert data["data"][0]["status"] == RunStatus.READY.value
    assert data["data"][0]["run_id"] == "20190110_1230_MACHINE123_FLOWCELL123_0012efg"
    assert data["data"][0]["run_time"] == "1230"


def test_get_runs_sorted_descending(client: TestClient, session: Session):
    # Test that we can get a list of illumina and ont runs and that they are sorted correctly.
    illumina_runs = [
        '251024_VH01530_60_222F3TMNX',
        '251024_VH01313_57_AAG5C2YM5',
        '251024_VH01104_68_AACWMYTHV',
        '251028_VH01122_43_AAGHL2MM5',
        '251028_VH00860_151_AAGH77FM5',
        '251024_VH00860_150_AACYKCJHV',
        '251024_M04788_0141_000000000-M26H5',
        '251022_VH01208_67_2222MNGNX',
        '251021_VH01313_56_AAG5C22M5'
    ]
    ont_runs = [
        '20251024_1345_X1_FAX88672_bb51b62d',
        '20251028_1751_P2S-00838-B_PBE85662_f19bd7df',
        '20251024_1241_X1_FBB20681_74ac5e0e',
        '20251024_1304_MN41452_FBA26253_63eb7009',
        '20251028_1751_P2S-00838-A_PBE82182_00809eee'
    ]
    # Add illumina runs to the database
    for run in illumina_runs:
        run_date, machine_id, run_number, flowcell_id = run.split('_')
        dt_obj = datetime.datetime.strptime(run_date, "%y%m%d")
        sequencing_run = SequencingRun(
            id=uuid4(),
            run_id=run,
            run_date=dt_obj.date(),
            machine_id=machine_id,
            run_number=run_number,
            flowcell_id=flowcell_id
        )
        session.add(sequencing_run)
    # Add ONT runs to the database
    for run in ont_runs:
        run_date, run_time, machine_id, flowcell_id, run_number = run.split('_')
        dt_obj = datetime.datetime.strptime(run_date, "%Y%m%d")
        sequencing_run = SequencingRun(
            id=uuid4(),
            run_id=run,
            run_date=dt_obj.date(),
            machine_id=machine_id,
            run_number=run_number,
            flowcell_id=flowcell_id,
            run_time=run_time
        )
        session.add(sequencing_run)
    session.commit()

    # Test get runs in DESCENDING order by run_date
    response = client.get("/api/v1/runs?per_page=20")
    assert response.status_code == 200
    data = response.json()
    assert data["total_items"] == len(illumina_runs) + len(ont_runs)

    # Check the order of the runs:
    descending_order = [
        '20251028_1751_P2S-00838-B_PBE85662_f19bd7df',
        '20251028_1751_P2S-00838-A_PBE82182_00809eee',

        '251028_VH01122_43_AAGHL2MM5',
        '251028_VH00860_151_AAGH77FM5',

        '20251024_1345_X1_FAX88672_bb51b62d',
        '20251024_1304_MN41452_FBA26253_63eb7009',
        '20251024_1241_X1_FBB20681_74ac5e0e',

        '251024_VH01530_60_222F3TMNX',
        '251024_VH01313_57_AAG5C2YM5',
        '251024_VH01104_68_AACWMYTHV',
        '251024_VH00860_150_AACYKCJHV',
        '251024_M04788_0141_000000000-M26H5',
        '251022_VH01208_67_2222MNGNX',
        '251021_VH01313_56_AAG5C22M5'
    ]
    # Assert the runs are returned in the correct order
    actual_order = [data["data"][i]["run_id"] for i in range(len(data["data"]))]
    assert actual_order == descending_order


def test_get_runs_sorted_ascending(client: TestClient, session: Session):
    # Test that we can get a list of illumina and ont runs and that they are sorted correctly.
    illumina_runs = [
        '251024_VH01530_60_222F3TMNX',
        '251024_VH01313_57_AAG5C2YM5',
        '251024_VH01104_68_AACWMYTHV',
        '251028_VH01122_43_AAGHL2MM5',
        '251028_VH00860_151_AAGH77FM5',
        '251024_VH00860_150_AACYKCJHV',
        '251024_M04788_0141_000000000-M26H5',
        '251022_VH01208_67_2222MNGNX',
        '251021_VH01313_56_AAG5C22M5'
    ]
    ont_runs = [
        '20251024_1345_X1_FAX88672_bb51b62d',
        '20251028_1751_P2S-00838-B_PBE85662_f19bd7df',
        '20251024_1241_X1_FBB20681_74ac5e0e',
        '20251024_1304_MN41452_FBA26253_63eb7009',
        '20251028_1751_P2S-00838-A_PBE82182_00809eee'
    ]
    # Add illumina runs to the database
    for run in illumina_runs:
        run_date, machine_id, run_number, flowcell_id = run.split('_')
        dt_obj = datetime.datetime.strptime(run_date, "%y%m%d")
        sequencing_run = SequencingRun(
            id=uuid4(),
            run_id=run,
            run_date=dt_obj.date(),
            machine_id=machine_id,
            run_number=run_number,
            flowcell_id=flowcell_id
        )
        session.add(sequencing_run)
    # Add ONT runs to the database
    for run in ont_runs:
        run_date, run_time, machine_id, flowcell_id, run_number = run.split('_')
        dt_obj = datetime.datetime.strptime(run_date, "%Y%m%d")
        sequencing_run = SequencingRun(
            id=uuid4(),
            run_id=run,
            run_date=dt_obj.date(),
            machine_id=machine_id,
            run_number=run_number,
            flowcell_id=flowcell_id,
            run_time=run_time
        )
        session.add(sequencing_run)
    session.commit()

    # Test get runs in ASCENDING order by run_date
    response = client.get("/api/v1/runs?per_page=20&sort_order=asc")
    assert response.status_code == 200
    data = response.json()
    assert data["total_items"] == len(illumina_runs) + len(ont_runs)

    # Check the order of the runs:
    ascending_order = [
        '251021_VH01313_56_AAG5C22M5',
        '251022_VH01208_67_2222MNGNX',
        '251024_VH01530_60_222F3TMNX',
        '251024_VH01313_57_AAG5C2YM5',
        '251024_VH01104_68_AACWMYTHV',
        '251024_VH00860_150_AACYKCJHV',
        '251024_M04788_0141_000000000-M26H5',

        '20251024_1241_X1_FBB20681_74ac5e0e',
        '20251024_1304_MN41452_FBA26253_63eb7009',
        '20251024_1345_X1_FAX88672_bb51b62d',

        '251028_VH01122_43_AAGHL2MM5',
        '251028_VH00860_151_AAGH77FM5',

        '20251028_1751_P2S-00838-B_PBE85662_f19bd7df',
        '20251028_1751_P2S-00838-A_PBE82182_00809eee',
    ]
    # Assert the runs are returned in the correct order
    actual_order = [data["data"][i]["run_id"] for i in range(len(data["data"]))]
    assert actual_order == ascending_order


###############################################################################
# Test GET /api/v1/runs/{run_id}
###############################################################################

def test_get_run_by_run_id(client: TestClient, session: Session):
    # Add a run to the database
    new_run = SequencingRun(
        id=uuid4(),
        run_id="190110_MACHINE123_0001_FLOWCELL123",
        run_date=datetime.date(2019, 1, 10),
        machine_id="MACHINE123",
        run_number="1",
        flowcell_id="FLOWCELL123",
        experiment_name="Test Experiment",
        run_folder_uri="/dir/path/to/run",
        status=RunStatus.READY,
    )
    session.add(new_run)
    session.commit()

    # Test that we can get a specific run by ID
    run_id = "190110_MACHINE123_0001_FLOWCELL123"
    response = client.get(f"/api/v1/runs/{run_id}")
    assert response.status_code == 200
    data = response.json()
    assert data["run_date"] == "2019-01-10"
    assert data["machine_id"] == "MACHINE123"
    assert data["run_number"] == "1"
    assert data["flowcell_id"] == "FLOWCELL123"
    assert data["experiment_name"] == "Test Experiment"
    assert data["run_folder_uri"] == "/dir/path/to/run"
    assert data["status"] == RunStatus.READY.value
    assert data["run_id"] == "190110_MACHINE123_0001_FLOWCELL123"


def test_get_run_ont(client: TestClient, session: Session):
    """Test that we can get ONT runs"""
    # Add a run to the database
    new_run = SequencingRun(
        id=uuid4(),
        run_id="20190110_1230_MACHINE123_FLOWCELL123_0012efg",
        run_date=datetime.date(2019, 1, 10),
        machine_id="MACHINE123",
        run_number="0012efg",
        flowcell_id="FLOWCELL123",
        experiment_name="Test Experiment",
        run_folder_uri="/dir/path/to/run",
        status=RunStatus.READY,
        run_time="1230",
    )
    session.add(new_run)
    session.commit()

    # Test that we can get a specific run by ID
    run_id = "20190110_1230_MACHINE123_FLOWCELL123_0012efg"
    response = client.get(f"/api/v1/runs/{run_id}")
    assert response.status_code == 200
    data = response.json()
    assert data["run_date"] == "2019-01-10"
    assert data["machine_id"] == "MACHINE123"
    assert data["run_number"] == "0012efg"
    assert data["flowcell_id"] == "FLOWCELL123"
    assert data["experiment_name"] == "Test Experiment"
    assert data["run_folder_uri"] == "/dir/path/to/run"
    assert data["status"] == RunStatus.READY.value
    assert data["run_id"] == "20190110_1230_MACHINE123_FLOWCELL123_0012efg"


###############################################################################
# Test GET /api/v1/runs/{run_id}/samplesheet
###############################################################################
def test_get_run_samplesheet_invalid_run(client: TestClient):
    """Test that we get the correct response when the run does not exist"""
    run_id = "NONEXISTENT_RUN"
    response = client.get(f"/api/v1/runs/{run_id}/samplesheet")
    assert response.status_code == 404
    data = response.json()
    assert data["detail"] == f"Run with ID {run_id} not found"


def test_get_run_samplesheet(client: TestClient, session: Session):
    """Test that we can get a runs samplesheet"""

    # Set the test run folder
    run_folder = (
        Path(__file__).parent.parent / "fixtures" / "190110_MACHINE123_0001_FLOWCELL123"
    )

    # Add a run to the database
    new_run = SequencingRun(
        id=uuid4(),
        run_id="190110_MACHINE123_0001_FLOWCELL123",
        run_date=datetime.date(2019, 1, 10),
        machine_id="MACHINE123",
        run_number="1",
        flowcell_id="FLOWCELL123",
        experiment_name="Test Experiment",
        run_folder_uri=run_folder.as_posix(),
        status=RunStatus.READY,
    )
    session.add(new_run)
    session.commit()

    # Test get samplesheet for the run
    run_id = "190110_MACHINE123_0001_FLOWCELL123"
    response = client.get(f"/api/v1/runs/{run_id}/samplesheet")
    assert response.status_code == 200
    data = response.json()
    assert data["Summary"]["run_date"] == "2019-01-10"
    assert data["Summary"]["machine_id"] == "MACHINE123"
    assert data["Summary"]["run_number"] == "1"
    assert data["Summary"]["run_time"] == ""
    assert data["Summary"]["flowcell_id"] == "FLOWCELL123"
    assert data["Summary"]["experiment_name"] == "Test Experiment"
    assert data["Summary"]["run_folder_uri"] == run_folder.as_posix()
    assert data["Summary"]["status"] == RunStatus.READY.value
    assert data["Summary"]["run_id"] == "190110_MACHINE123_0001_FLOWCELL123"
    assert "id" not in data["Summary"]  # Database ID should not be exposed


def test_get_run_samplesheet_with_bom(client: TestClient, session: Session):
    """A samplesheet encoded with a UTF-8 BOM should still parse correctly."""

    # This fixture's SampleSheet.csv is encoded utf-8-sig (leading BOM)
    run_folder = (
        Path(__file__).parent.parent / "fixtures" / "190110_MACHINE123_0003_BOMFLOWCELL"
    )

    new_run = SequencingRun(
        id=uuid4(),
        run_id="190110_MACHINE123_0003_BOMFLOWCELL",
        run_date=datetime.date(2019, 1, 10),
        machine_id="MACHINE123",
        run_number="3",
        flowcell_id="BOMFLOWCELL",
        experiment_name="Test Experiment",
        run_folder_uri=run_folder.as_posix(),
        status=RunStatus.READY,
    )
    session.add(new_run)
    session.commit()

    run_id = "190110_MACHINE123_0003_BOMFLOWCELL"
    response = client.get(f"/api/v1/runs/{run_id}/samplesheet")
    assert response.status_code == 200
    data = response.json()
    # The BOM must not leak into the first parsed Header key/section
    assert "Header" in data
    assert data["Header"]
    assert not any(key.startswith("﻿") for key in data["Header"])


def test_get_run_samplesheet_no_result(client: TestClient, session: Session):
    """Test that we get the correct response when no samplesheet is available"""

    # Set the test run folder
    run_folder = (
        Path(__file__).parent.parent / "fixtures" / "190110_MACHINE123_0002_FLOWCELL123"
    )

    # Add a run to the database
    new_run = SequencingRun(
        id=uuid4(),
        run_id="190110_MACHINE123_0002_FLOWCELL123",
        run_date=datetime.date(2019, 1, 10),
        machine_id="MACHINE123",
        run_number="2",
        flowcell_id="FLOWCELL123",
        experiment_name="Test Experiment",
        run_folder_uri=run_folder.as_posix(),
        status=RunStatus.READY,
    )
    session.add(new_run)
    session.commit()

    # Test get samplesheet for the run
    run_id = "190110_MACHINE123_0002_FLOWCELL123"
    response = client.get(f"/api/v1/runs/{run_id}/samplesheet")
    assert response.status_code == 204


def test_get_run_samplesheet_invalid_samplesheet(client: TestClient, session: Session):
    """A stored samplesheet that cannot be parsed returns 422 with the reason"""

    # This fixture's SampleSheet.csv has two samples with the same index pair
    run_folder = (
        Path(__file__).parent.parent / "fixtures" / "190110_MACHINE123_0004_DUPINDEX"
    )

    new_run = SequencingRun(
        id=uuid4(),
        run_id="190110_MACHINE123_0004_DUPINDEX",
        run_date=datetime.date(2019, 1, 10),
        machine_id="MACHINE123",
        run_number="4",
        flowcell_id="DUPINDEX",
        experiment_name="Test Experiment",
        run_folder_uri=run_folder.as_posix(),
        status=RunStatus.READY,
    )
    session.add(new_run)
    session.commit()

    run_id = "190110_MACHINE123_0004_DUPINDEX"
    response = client.get(f"/api/v1/runs/{run_id}/samplesheet")
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail.startswith(f"SampleSheet.csv for run {run_id} could not be parsed: ")
    assert "Sample index combination for Sample_2" in detail
    assert "has already been added on this lane or flowcell: Sample_1" in detail


@patch('api.runs.services.smart_open')
def test_get_run_samplesheet_no_s3_credentials(
    mock_smart_open, client: TestClient, session: Session
):
    """Test that we get the correct response when no AWS credentials are configured"""

    # Mock opening the samplesheet to raise NoCredentialsError
    mock_smart_open.side_effect = NoCredentialsError()

    # Set the test run folder to an S3 path
    run_folder = "s3://bucket/path/to/run"

    # Add a run to the database
    new_run = SequencingRun(
        id=uuid4(),
        run_id="190110_MACHINE123_0001_FLOWCELL123",
        run_date=datetime.date(2019, 1, 10),
        machine_id="MACHINE123",
        run_number="1",
        flowcell_id="FLOWCELL123",
        experiment_name="Test Experiment",
        run_folder_uri=run_folder,
        status=RunStatus.READY,
    )
    session.add(new_run)
    session.commit()

    # Test get samplesheet for the run
    run_id = "190110_MACHINE123_0001_FLOWCELL123"
    response = client.get(f"/api/v1/runs/{run_id}/samplesheet")
    assert response.status_code == 500
    data = response.json()
    expected_detail = (
        "Error accessing samplesheet: "
        "botocore.exceptions.NoCredentialsError: Unable to locate credentials"
    )
    assert data["detail"] == expected_detail


def test_get_run_metrics_invalid_run(client: TestClient):
    """Test that we get the correct response when the run does not exist"""
    run_id = "NONEXISTENT_RUN"
    response = client.get(f"/api/v1/runs/{run_id}/metrics")
    assert response.status_code == 404
    data = response.json()
    assert data["detail"] == f"Run with ID {run_id} not found"


def test_get_run_metrics(client: TestClient, session: Session):
    """Test that we can get a runs demux metrics"""

    # Set the test run folder
    run_folder = (
        Path(__file__).parent.parent / "fixtures" / "190110_MACHINE123_0001_FLOWCELL123"
    )

    # Add a run to the database
    new_run = SequencingRun(
        id=uuid4(),
        run_id="190110_MACHINE123_0001_FLOWCELL123",
        run_date=datetime.date(2019, 1, 10),
        machine_id="MACHINE123",
        run_number="1",
        flowcell_id="FLOWCELL123",
        experiment_name="Test Experiment",
        run_folder_uri=run_folder.as_posix(),
        status=RunStatus.READY,
    )
    session.add(new_run)
    session.commit()

    # Test get metrics for the run
    run_id = "190110_MACHINE123_0001_FLOWCELL123"
    response = client.get(f"/api/v1/runs/{run_id}/metrics")
    assert response.status_code == 200
    data = response.json()
    assert data["RunNumber"] == 1
    assert data["Flowcell"] == "FLOWCELL123"


def test_get_run_metrics_no_result(client: TestClient, session: Session):
    """Test that we can get a runs demux metrics"""

    # Set the test run folder
    run_folder = (
        Path(__file__).parent.parent / "fixtures" / "190110_MACHINE123_0002_FLOWCELL123"
    )

    # Add a run to the database
    new_run = SequencingRun(
        id=uuid4(),
        run_id="190110_MACHINE123_0002_FLOWCELL123",
        run_date=datetime.date(2019, 1, 10),
        machine_id="MACHINE123",
        run_number="2",
        flowcell_id="FLOWCELL123",
        experiment_name="Test Experiment",
        run_folder_uri=run_folder.as_posix(),
        status=RunStatus.READY,
    )
    session.add(new_run)
    session.commit()

    # Test get metrics for the run
    run_id = "190110_MACHINE123_0002_FLOWCELL123"
    response = client.get(f"/api/v1/runs/{run_id}/metrics")
    assert response.status_code == 204


def test_update_run_status(client: TestClient, session: Session):
    """Test that we can update a runs status"""

    # Add a run to the database
    new_run = SequencingRun(
        id=uuid4(),
        run_id="190110_MACHINE123_0001_FLOWCELL123",
        run_date=datetime.date(2019, 1, 10),
        machine_id="MACHINE123",
        run_number="1",
        flowcell_id="FLOWCELL123",
        experiment_name="Test Experiment",
        run_folder_uri="/dir/path/to/run",
        status=RunStatus.IN_PROGRESS,
    )
    session.add(new_run)
    session.commit()

    # Test update the run status
    run_id = "190110_MACHINE123_0001_FLOWCELL123"
    update_data = {"run_status": RunStatus.READY}
    response = client.put(f"/api/v1/runs/{run_id}", json=update_data)
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == RunStatus.READY.value
    assert data["run_id"] == "190110_MACHINE123_0001_FLOWCELL123"

    # Test that we can't specifiy an invalid status
    update_data = {"run_status": "INVALID_STATUS"}
    response = client.put(f"/api/v1/runs/{run_id}", json=update_data)
    assert response.status_code == 422


def test_update_run_status_ont(client: TestClient, session: Session):
    """Test that we can update an ont run status"""

    # Add a run to the database
    new_run = SequencingRun(
        id=uuid4(),
        run_id="20190110_1230_MACHINE123_FLOWCELL123_0012efg",
        run_date=datetime.date(2019, 1, 10),
        machine_id="MACHINE123",
        run_number="0001",
        flowcell_id="FLOWCELL123",
        experiment_name="Test Experiment",
        run_folder_uri="/dir/path/to/run",
        status=RunStatus.IN_PROGRESS,
        run_time="1230",
    )
    session.add(new_run)
    session.commit()

    # Test update the run status
    run_id = "20190110_1230_MACHINE123_FLOWCELL123_0012efg"
    update_data = {"run_status": RunStatus.READY}
    response = client.put(f"/api/v1/runs/{run_id}", json=update_data)
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == RunStatus.READY.value
    assert data["run_id"] == "20190110_1230_MACHINE123_FLOWCELL123_0012efg"

    # Test that we can't specifiy an invalid status
    update_data = {"run_status": "INVALID_STATUS"}
    response = client.put(f"/api/v1/runs/{run_id}", json=update_data)
    assert response.status_code == 422


def test_upload_run_samplesheet(client: TestClient, session: Session, tmp_path: Path):
    """Test that we can upload a samplesheet for a run"""

    # Set the test run folder
    run_folder = tmp_path

    # Add a run to the database
    new_run = SequencingRun(
        id=uuid4(),
        run_id="190110_MACHINE123_0001_FLOWCELL123",
        run_date=datetime.date(2019, 1, 10),
        machine_id="MACHINE123",
        run_number="1",
        flowcell_id="FLOWCELL123",
        experiment_name="Test Experiment",
        run_folder_uri=run_folder.as_posix(),
        status=RunStatus.READY,
    )
    session.add(new_run)
    session.commit()

    # Upload the samplesheet via the API
    run_id = "190110_MACHINE123_0001_FLOWCELL123"

    with open("tests/fixtures/190110_MACHINE123_0001_FLOWCELL123/SampleSheet.csv", "rb") as f:
        files = {"file": ("SampleSheet.csv", f, "text/csv")}
        response = client.post(f"/api/v1/runs/{run_id}/samplesheet", files=files)
    assert response.status_code == 201
    data = response.json()
    assert data["Header"]["Experiment Name"] == "Test Experiment"
    assert data["Reads"] == [151, 151]
    assert [row["Sample_ID"] for row in data["Data"]] == ["Sample_1", "Sample_2"]
    assert "index2" in data["DataCols"]

    # The uploaded bytes are stored unchanged in the run folder
    with open("tests/fixtures/190110_MACHINE123_0001_FLOWCELL123/SampleSheet.csv", "rb") as f:
        assert (run_folder / "SampleSheet.csv").read_bytes() == f.read()


VALID_SAMPLESHEET = Path("tests/fixtures/190110_MACHINE123_0001_FLOWCELL123/SampleSheet.csv")
DUPLICATE_INDEX_SAMPLESHEET = Path(
    "tests/fixtures/190110_MACHINE123_0004_DUPINDEX/SampleSheet.csv"
)


def _add_upload_run(session: Session, run_folder: Path) -> str:
    """Add a run whose folder is ``run_folder`` and return its run_id"""
    new_run = SequencingRun(
        id=uuid4(),
        run_id="190110_MACHINE123_0001_FLOWCELL123",
        run_date=datetime.date(2019, 1, 10),
        machine_id="MACHINE123",
        run_number="1",
        flowcell_id="FLOWCELL123",
        experiment_name="Test Experiment",
        run_folder_uri=run_folder.as_posix(),
        status=RunStatus.READY,
    )
    session.add(new_run)
    session.commit()
    return new_run.run_id


def test_upload_run_samplesheet_with_bom(
    client: TestClient, session: Session, tmp_path: Path
):
    """A samplesheet with a UTF-8 BOM is accepted and stored as uploaded"""
    run_id = _add_upload_run(session, tmp_path)
    content = b"\xef\xbb\xbf" + VALID_SAMPLESHEET.read_bytes()

    files = {"file": ("SampleSheet.csv", content, "text/csv")}
    response = client.post(f"/api/v1/runs/{run_id}/samplesheet", files=files)
    assert response.status_code == 201
    data = response.json()
    assert "IEMFileVersion" in data["Header"]
    assert len(data["Data"]) == 2
    assert (tmp_path / "SampleSheet.csv").read_bytes() == content


def test_upload_run_samplesheet_invalid_is_rejected(
    client: TestClient, session: Session, tmp_path: Path
):
    """An invalid samplesheet is rejected with the reason and is not stored"""
    run_id = _add_upload_run(session, tmp_path)

    files = {
        "file": ("SampleSheet.csv", DUPLICATE_INDEX_SAMPLESHEET.read_bytes(), "text/csv")
    }
    response = client.post(f"/api/v1/runs/{run_id}/samplesheet", files=files)
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail.startswith("Invalid samplesheet: ")
    assert "Sample index combination for Sample_2" in detail
    assert "has already been added on this lane or flowcell: Sample_1" in detail
    assert detail.endswith("The file was not saved.")
    assert not (tmp_path / "SampleSheet.csv").exists()


def test_upload_run_samplesheet_invalid_keeps_existing(
    client: TestClient, session: Session, tmp_path: Path
):
    """A rejected upload leaves the samplesheet already stored for the run intact"""
    run_id = _add_upload_run(session, tmp_path)
    existing = VALID_SAMPLESHEET.read_bytes()
    (tmp_path / "SampleSheet.csv").write_bytes(existing)

    files = {
        "file": ("SampleSheet.csv", DUPLICATE_INDEX_SAMPLESHEET.read_bytes(), "text/csv")
    }
    response = client.post(f"/api/v1/runs/{run_id}/samplesheet", files=files)
    assert response.status_code == 422
    assert (tmp_path / "SampleSheet.csv").read_bytes() == existing

    # The run's samplesheet is still readable
    response = client.get(f"/api/v1/runs/{run_id}/samplesheet")
    assert response.status_code == 200
    assert len(response.json()["Data"]) == 2


def test_upload_run_samplesheet_not_utf8_is_rejected(
    client: TestClient, session: Session, tmp_path: Path
):
    """A file that is not UTF-8 text is rejected and is not stored"""
    run_id = _add_upload_run(session, tmp_path)

    files = {"file": ("SampleSheet.csv", b"\xff\xfe[\x00H\x00", "text/csv")}
    response = client.post(f"/api/v1/runs/{run_id}/samplesheet", files=files)
    assert response.status_code == 422
    assert response.json()["detail"] == (
        "Invalid samplesheet: the file is not UTF-8 text. The file was not saved."
    )
    assert not (tmp_path / "SampleSheet.csv").exists()


def test_search_runs(client: TestClient):
    """
    Run search that returns a SequencingRunsPublic model
    with sorting and pagination for rendering the table
    on the illumin_runs page.

    This is equivalent to the get runs endpoint, except that
    the searching and pagination is handled by OpenSearch, rather
    than handling pagination from the database.
    """
    # Add a run to the database
    # NOTE: should be added to db directly; this is not the code under test.
    new_run = {
        "run_id": "190110_MACHINE123_0001_FLOWCELL123",
        "run_date": "2019-01-10",
        "machine_id": "MACHINE123",
        "run_number": "0001",
        "flowcell_id": "FLOWCELL123",
        "experiment_name": "Test Experiment AI",
        "run_folder_uri": "s3://bucket/path/to/run",
        "status": RunStatus.READY,
    }
    response = client.post("/api/v1/runs", json=new_run)
    assert response.status_code == 201

    # Test
    url = "/api/v1/runs/search"
    query_string = "query=AI&page=1&per_page=20&sort_by=run_id&sort_order=desc"
    response = client.get(f"{url}?{query_string}")

    assert response.status_code == 200
    assert response.json() == {
        "data": [
            {
                "run_id": "190110_MACHINE123_0001_FLOWCELL123",
                "run_date": "2019-01-10",
                "machine_id": "MACHINE123",
                "run_number": "1",
                "flowcell_id": "FLOWCELL123",
                "experiment_name": "Test Experiment AI",
                "run_folder_uri": "s3://bucket/path/to/run",
                "status": "Ready",
                "run_time": None,
            }
        ],
        "total_items": 1,
        "total_pages": 1,
        "current_page": 1,
        "per_page": 20,
        "has_next": False,
        "has_prev": False,
    }


def test_search_runs_db_opensearch_out_of_sync(client: TestClient, session: Session):
    """
    Test when the database and OpenSearch are out of sync.  OpenSearch will return
    a run that does not exist in the database.  Make sure the API handles this gracefully.
    """
    # Add a run
    new_run = {
        "run_id": "190110_MACHINE123_0001_FLOWCELL123",
        "run_date": "2019-01-10",
        "machine_id": "MACHINE123",
        "run_number": "0001",
        "flowcell_id": "FLOWCELL123",
        "experiment_name": "Test Experiment AI",
        "run_folder_uri": "s3://bucket/path/to/run",
        "status": RunStatus.READY,
    }
    response = client.post("/api/v1/runs", json=new_run)
    assert response.status_code == 201

    # Flush to ensure data is written to the database
    session.flush()

    # Now delete from database to simulate out of sync
    run = session.exec(
        select(SequencingRun).where(
            SequencingRun.flowcell_id == 'FLOWCELL123',
        )
    ).first()
    session.delete(run)
    session.commit()

    # Test
    # OpenSearch will return the run, but the database will not have it
    url = "/api/v1/runs/search"
    query_string = "query=AI&page=1&per_page=20&sort_by=run_id&sort_order=desc"
    response = client.get(f"{url}?{query_string}")

    assert response.status_code == 200
    assert response.json() == {
        "data": [
        ],
        "total_items": 1,
        "total_pages": 1,
        "current_page": 1,
        "per_page": 20,
        "has_next": False,
        "has_prev": False,
    }


# ============================
# Demultiplex Workflow Tests
# ============================

class TestDemuxAPI:
    """Test demux API endpoints"""

    def test_list_demux_workflows_empty(self, client: TestClient, mock_s3_client):
        """Test listing demux workflows when bucket is empty"""
        # Setup empty bucket
        mock_s3_client.setup_bucket("test-tool-configs-bucket", "", [], [])

        response = client.get("/api/v1/runs/demultiplex")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        assert len(data) == 0

    def test_list_demux_workflows_when_setting_is_unset(
        self, client: TestClient, session, mock_s3_client
    ):
        """A fresh install has no DEMUX_WORKFLOW_CONFIGS_BUCKET_URI: answer [] instead of 500"""
        from api.settings.models import Setting

        setting = session.get(Setting, "DEMUX_WORKFLOW_CONFIGS_BUCKET_URI")
        assert setting is not None  # seeded by conftest
        session.delete(setting)
        session.commit()

        response = client.get("/api/v1/runs/demultiplex")
        assert response.status_code == 200
        assert response.json() == []

    def test_list_demux_workflows_with_configs(self, client: TestClient, mock_s3_client):
        """Test listing demux workflows when multiple configs exist"""
        # Setup bucket with multiple workflow config files
        files = [
            {
                "Key": "bcl2fastq.yaml",
                "LastModified": "2024-01-01T12:00:00",
                "Size": 1024,
            },
            {
                "Key": "cellranger-mkfastq.yaml",
                "LastModified": "2024-01-02T12:00:00",
                "Size": 2048,
            },
            {
                "Key": "ontbasecalling.yml",
                "LastModified": "2024-01-03T12:00:00",
                "Size": 1536,
            },
            # Non-yaml files should be ignored
            {
                "Key": "README.md",
                "LastModified": "2024-01-04T12:00:00",
                "Size": 512,
            },
        ]
        mock_s3_client.setup_bucket("test-tool-configs-bucket", "", files, [])

        response = client.get("/api/v1/runs/demultiplex")
        assert response.status_code == 200
        data = response.json()
        assert isinstance(data, list)
        assert len(data) == 3
        assert "bcl2fastq" in data
        assert "cellranger-mkfastq" in data
        assert "ontbasecalling" in data
        assert "README" not in data  # Non-yaml files excluded

    def test_get_demux_workflow_config_basic(self, client: TestClient, mock_s3_client):
        """Test retrieving a demux workflow config without aws_batch section"""
        # Create a basic workflow config without aws_batch
        tool_config_yaml = """
version: 1
workflow_id: bcl2fastq
workflow_name: BCL to FASTQ
workflow_description: Demultiplex Illumina Runs
inputs:
  - name: s3_run_folder_path
    desc: S3 Run Folder Path
    type: String
    required: true
  - name: command_line_options
    desc: Command-Line Options
    type: String
    default: --barcode-mismatches=1
  - name: assay_method
    desc: Assay Method
    type: Enum
    options:
      - RNA-Seq
      - WES
      - WGS
    required: true
help: Run Illumina bcl2fastq on an Illumina run
tags:
  - name: illumina_run
"""
        # Store in mock S3
        mock_s3_client.put_object(
            Bucket="test-tool-configs-bucket",
            Key="bcl2fastq.yaml",
            Body=tool_config_yaml.encode("utf-8"),
        )

        response = client.get("/api/v1/runs/demultiplex/bcl2fastq")
        assert response.status_code == 200
        data = response.json()

        assert data["version"] == 1
        assert data["workflow_id"] == "bcl2fastq"
        assert data["workflow_name"] == "BCL to FASTQ"
        assert data["workflow_description"] == "Demultiplex Illumina Runs"
        assert data["help"] == "Run Illumina bcl2fastq on an Illumina run"
        assert len(data["inputs"]) == 3
        assert len(data["tags"]) == 1
        assert data["tags"][0]["name"] == "illumina_run"
        # aws_batch should be None when not present
        assert data.get("aws_batch") is None

    def test_get_demux_workflow_config_with_aws_batch(self, client: TestClient, mock_s3_client):
        """Test retrieving a demux workflow config with aws_batch section"""
        # Create a workflow config WITH aws_batch
        tool_config_yaml = """
version: 1
workflow_id: cellranger-mkfastq
workflow_name: CellRanger mkfastq
workflow_description: Demultiplex Illumina run with CellRanger
inputs:
  - name: s3_run_folder_path
    desc: S3 Run Folder Path
    type: String
    required: true
  - name: barcode_mismatches
    desc: Barcode Mismatches
    type: Integer
    default: 1
help: Run cellranger mkfastq on an Illumina run
tags:
  - name: illumina_run
aws_batch:
  job_name: cellranger-mkfastq-test
  job_definition: ngs360-cellranger:11
  job_queue: cellRangerJobQueue-2fe9b27d39b85fa
  command: mkfastq.sh
  environment:
    - name: S3_RUNFOLDER_PATH
      value: "{{ s3_run_folder_path }}"
    - name: MKFASTQ_OPTS
      value: --barcode-mismatches={{ barcode_mismatches }}
    - name: USER
      value: "{{ user }}"
"""
        # Store in mock S3
        mock_s3_client.put_object(
            Bucket="test-tool-configs-bucket",
            Key="cellranger-mkfastq.yaml",
            Body=tool_config_yaml.encode("utf-8"),
        )

        response = client.get("/api/v1/runs/demultiplex/cellranger-mkfastq")
        assert response.status_code == 200
        data = response.json()

        assert data["version"] == 1
        assert data["workflow_id"] == "cellranger-mkfastq"
        assert data["workflow_name"] == "CellRanger mkfastq"

        # Verify aws_batch section is present and correct
        assert "aws_batch" in data
        assert data["aws_batch"] is not None
        aws_batch = data["aws_batch"]
        assert aws_batch["job_name"] == "cellranger-mkfastq-test"
        assert aws_batch["job_definition"] == "ngs360-cellranger:11"
        assert aws_batch["job_queue"] == "cellRangerJobQueue-2fe9b27d39b85fa"
        assert aws_batch["command"] == "mkfastq.sh"

        # Verify environment variables
        assert "environment" in aws_batch
        assert len(aws_batch["environment"]) == 3
        env_vars = {env["name"]: env["value"] for env in aws_batch["environment"]}
        assert "S3_RUNFOLDER_PATH" in env_vars
        assert env_vars["S3_RUNFOLDER_PATH"] == "{{ s3_run_folder_path }}"
        assert "MKFASTQ_OPTS" in env_vars
        assert env_vars["MKFASTQ_OPTS"] == "--barcode-mismatches={{ barcode_mismatches }}"
        assert "USER" in env_vars
        assert env_vars["USER"] == "{{ user }}"

    def test_get_demux_workflow_config_with_aws_batch_no_environment(
        self, client: TestClient, mock_s3_client
    ):
        """Test retrieving a demux workflow config with aws_batch but no environment section"""
        # Create a workflow config with minimal aws_batch (no environment vars)
        tool_config_yaml = """
version: 1
workflow_id: simple-tool
workflow_name: Simple Tool
workflow_description: A simple tool
inputs:
  - name: input_file
    desc: Input File
    type: String
    required: true
help: Simple tool help
tags:
  - name: basic
aws_batch:
  job_name: simple-job
  job_definition: simple-def:1
  job_queue: simple-queue
  command: run.sh
"""
        # Store in mock S3
        mock_s3_client.put_object(
            Bucket="test-tool-configs-bucket",
            Key="simple-tool.yaml",
            Body=tool_config_yaml.encode("utf-8"),
        )

        response = client.get("/api/v1/runs/demultiplex/simple-tool")
        assert response.status_code == 200
        data = response.json()

        # Verify aws_batch section is present but environment is None or empty
        assert "aws_batch" in data
        aws_batch = data["aws_batch"]
        assert aws_batch["job_name"] == "simple-job"
        assert aws_batch["command"] == "run.sh"
        # environment should be None or empty list
        assert aws_batch.get("environment") is None or aws_batch.get("environment") == []

    def test_get_demux_workflow_config_yml_extension(self, client: TestClient, mock_s3_client):
        """Test retrieving a demux workflow config with .yml extension (not .yaml)"""
        tool_config_yaml = """
version: 1
workflow_id: ont-tool
workflow_name: ONT Tool
workflow_description: Oxford Nanopore Tool
inputs:
  - name: input_path
    desc: Input Path
    type: String
    required: true
help: ONT basecalling
tags:
  - name: ont
"""
        # Store with .yml extension
        mock_s3_client.put_object(
            Bucket="test-tool-configs-bucket",
            Key="ont-tool.yml",
            Body=tool_config_yaml.encode("utf-8"),
        )

        response = client.get("/api/v1/runs/demultiplex/ont-tool")
        assert response.status_code == 200
        data = response.json()
        assert data["workflow_id"] == "ont-tool"

    def test_get_demux_workflow_config_not_found(self, client: TestClient, mock_s3_client):
        """Test retrieving a non-existent demux workflow config"""
        response = client.get("/api/v1/runs/demultiplex/nonexistent-tool")
        assert response.status_code == 404
        assert "not found" in response.json()["detail"].lower()

    def test_get_demux_workflow_config_invalid_yaml(self, client: TestClient, mock_s3_client):
        """Test retrieving a demux workflow config with invalid YAML"""
        # Use YAML with unclosed bracket to ensure parse error
        invalid_yaml = """
version: 1
workflow_id: broken-tool
inputs: [
  missing closing bracket
"""
        mock_s3_client.put_object(
            Bucket="test-tool-configs-bucket",
            Key="broken-tool.yaml",
            Body=invalid_yaml.encode("utf-8"),
        )

        response = client.get("/api/v1/runs/demultiplex/broken-tool")
        assert response.status_code == 422
        assert "yaml" in response.json()["detail"].lower()

    def test_list_demux_workflows_s3_error_no_credentials(
        self, client: TestClient, mock_s3_client
    ):
        """Test list demux workflows when AWS credentials are missing"""
        mock_s3_client.simulate_error("NoCredentialsError")

        response = client.get("/api/v1/runs/demultiplex")
        assert response.status_code == 401
        assert "credentials" in response.json()["detail"].lower()

    def test_list_demux_workflows_s3_error_no_bucket(
        self, client: TestClient, mock_s3_client
    ):
        """Test list demux workflows when S3 bucket doesn't exist"""
        mock_s3_client.simulate_error("NoSuchBucket")

        response = client.get("/api/v1/runs/demultiplex")
        assert response.status_code == 404
        assert "bucket" in response.json()["detail"].lower()

    def test_list_demux_workflows_s3_error_access_denied(
        self, client: TestClient, mock_s3_client
    ):
        """Test list demux workflows when access is denied"""
        mock_s3_client.simulate_error("AccessDenied")

        response = client.get("/api/v1/runs/demultiplex")
        assert response.status_code == 403
        assert "denied" in response.json()["detail"].lower()

    def test_get_demux_workflow_config_s3_error_no_credentials(
        self, client: TestClient, mock_s3_client
    ):
        """Test get demux workflow config when AWS credentials are missing"""
        mock_s3_client.simulate_error("NoCredentialsError")

        response = client.get("/api/v1/runs/demultiplex/some-tool")
        assert response.status_code == 401
        assert "credentials" in response.json()["detail"].lower()


class TestDemuxWorkflowConfigModels:
    """Test Pydantic models for workflow configs"""

    def test_demux_workflow_config_input_enum_requires_options(self):
        """Test that Enum input type requires options"""
        from pydantic import ValidationError
        from api.runs.models import DemuxWorkflowConfigInput, InputType

        # This should fail - Enum without options
        with pytest.raises(ValidationError) as exc_info:
            DemuxWorkflowConfigInput(
                name="assay",
                desc="Assay Type",
                type=InputType.ENUM,
                required=True,
            )

        # Verify the error mentions options
        assert "options" in str(exc_info.value).lower()

    def test_demux_workflow_config_input_enum_with_options(self):
        """Test that Enum input type works with options"""
        from api.runs.models import DemuxWorkflowConfigInput, InputType

        input_config = DemuxWorkflowConfigInput(
            name="assay",
            desc="Assay Type",
            type=InputType.ENUM,
            required=True,
            options=["RNA-Seq", "WES", "WGS"],
        )
        assert input_config.name == "assay"
        assert input_config.type == InputType.ENUM
        assert len(input_config.options) == 3

    def test_demux_workflow_config_input_string_type(self):
        """Test String input type doesn't require options"""
        from api.runs.models import DemuxWorkflowConfigInput, InputType

        input_config = DemuxWorkflowConfigInput(
            name="file_path",
            desc="File Path",
            type=InputType.STRING,
            required=True,
        )
        assert input_config.name == "file_path"
        assert input_config.type == InputType.STRING
        assert input_config.options is None

    def test_demux_workflow_config_input_integer_type(self):
        """Test Integer input type"""
        from api.runs.models import DemuxWorkflowConfigInput, InputType

        input_config = DemuxWorkflowConfigInput(
            name="threads",
            desc="Number of threads",
            type=InputType.INTEGER,
            default=4,
        )
        assert input_config.name == "threads"
        assert input_config.type == InputType.INTEGER
        assert input_config.default == 4

    def test_demux_workflow_config_input_boolean_type(self):
        """Test Boolean input type"""
        from api.runs.models import DemuxWorkflowConfigInput, InputType

        input_config = DemuxWorkflowConfigInput(
            name="verbose",
            desc="Verbose output",
            type=InputType.BOOLEAN,
            default=False,
        )
        assert input_config.name == "verbose"
        assert input_config.type == InputType.BOOLEAN
        assert input_config.default is False

    def test_demux_workflow_config_complete_with_aws_batch(self):
        """Test complete DemuxWorkflowConfig with aws_batch"""
        from api.jobs.models import AwsBatchEnvironment, AwsBatchConfig
        from api.runs.models import (
            DemuxWorkflowConfig,
            DemuxWorkflowConfigInput,
            DemuxWorkflowTag,
            InputType
        )

        tool_config = DemuxWorkflowConfig(
            version=1,
            workflow_id="test-tool",
            workflow_name="Test Tool",
            workflow_description="A test tool",
            inputs=[
                DemuxWorkflowConfigInput(
                    name="input1",
                    desc="Input 1",
                    type=InputType.STRING,
                    required=True,
                )
            ],
            help="Help text",
            tags=[DemuxWorkflowTag(name="test")],
            aws_batch=AwsBatchConfig(
                job_name="test-job",
                job_definition="test-def:1",
                job_queue="test-queue",
                command="run.sh",
                environment=[
                    AwsBatchEnvironment(name="VAR1", value="value1")
                ],
            ),
        )

        assert tool_config.version == 1
        assert tool_config.workflow_id == "test-tool"
        assert tool_config.aws_batch is not None
        assert tool_config.aws_batch.job_name == "test-job"
        assert len(tool_config.aws_batch.environment) == 1

    def test_demux_workflow_config_without_aws_batch(self):
        """Test DemuxWorkflowConfig without aws_batch (should be None)"""
        from api.runs.models import (
            DemuxWorkflowConfig,
            DemuxWorkflowConfigInput,
            DemuxWorkflowTag,
            InputType
        )

        tool_config = DemuxWorkflowConfig(
            version=1,
            workflow_id="test-tool",
            workflow_name="Test Tool",
            workflow_description="A test tool",
            inputs=[
                DemuxWorkflowConfigInput(
                    name="input1",
                    desc="Input 1",
                    type=InputType.STRING,
                    required=True,
                )
            ],
            help="Help text",
            tags=[DemuxWorkflowTag(name="test")],
        )

        assert tool_config.version == 1
        assert tool_config.workflow_id == "test-tool"
        assert tool_config.aws_batch is None


class TestSubmitJobEndpoint:
    """Test the submit job endpoint and related services"""

    def test_submit_job_success(
        self, client: TestClient, mock_s3_client, monkeypatch, test_user
    ):
        """Test successful job submission"""
        # Log in user first
        login_response = client.post(
            "/api/v1/auth/login",
            data={
                "username": test_user.email,
                "password": "TestPassword123"
            }
        )
        assert login_response.status_code == 200
        token = login_response.json()["access_token"]
        client.headers.update({"Authorization": f"Bearer {token}"})

        # Setup workflow config with aws_batch
        tool_config_yaml = """
version: 1
workflow_id: cellranger-mkfastq
workflow_name: CellRanger mkfastq
workflow_description: Demultiplex Illumina run with CellRanger
inputs:
  - name: s3_run_folder_path
    desc: S3 Run Folder Path
    type: String
    required: true
  - name: barcode_mismatches
    desc: Barcode Mismatches
    type: Integer
    default: 1
  - name: user
    desc: User
    type: String
    required: true
help: Run cellranger mkfastq on an Illumina run
tags:
  - name: illumina_run
aws_batch:
  job_name: cellranger-mkfastq-{{ s3_run_folder_path.split('/')[-1] }}
  job_definition: ngs360-cellranger:11
  job_queue: cellRangerJobQueue-2fe9b27d39b85fa
  command: mkfastq.sh
  environment:
    - name: S3_RUNFOLDER_PATH
      value: "{{ s3_run_folder_path }}"
    - name: MKFASTQ_OPTS
      value: --barcode-mismatches={{ barcode_mismatches }}
    - name: USER
      value: "{{ user }}"
"""
        mock_s3_client.put_object(
            Bucket="test-tool-configs-bucket",
            Key="cellranger-mkfastq.yaml",
            Body=tool_config_yaml.encode("utf-8"),
        )

        # Mock boto3 batch client
        mock_batch_response = {
            "jobId": "test-job-123",
            "jobName": "cellranger-mkfastq-test-run",
        }

        class MockBatchClient:
            def submit_job(self, **kwargs):
                return mock_batch_response

        def mock_boto3_client(service_name, region_name=None):
            if service_name == "batch":
                return MockBatchClient()
            return None

        monkeypatch.setattr("boto3.client", mock_boto3_client)

        # Submit job
        request_body = {
            "workflow_id": "cellranger-mkfastq",
            "run_id": "190110_MACHINE123_0001_FLOWCELL123",
            "inputs": {
                "s3_run_folder_path": "s3://bucket/test-run",
                "barcode_mismatches": 1,
            },
        }

        response = client.post(
            "/api/v1/runs/demultiplex", json=request_body
        )

        assert response.status_code == 200
        data = response.json()
        assert "id" in data
        assert "status" in data
        assert "command" in data
        assert data["id"] == "test-job-123"
        assert data["name"] == "cellranger-mkfastq-test-run"
        assert data["command"] == "mkfastq.sh"
        assert data["user"] == test_user.username
        # The job is attributed to the run it was submitted against, which is
        # what puts it on that run's Jobs tab. project_id stays unset: a
        # flowcell's demultiplexing spans every project with samples on it.
        assert data["sequencing_run_id"] == "190110_MACHINE123_0001_FLOWCELL123"
        assert data["project_id"] is None

    def test_submit_job_with_jinja_expressions(
        self, client: TestClient, mock_s3_client, monkeypatch, test_user
    ):
        """Test job submission with Jinja2 expressions in template"""
        # Log in user first
        login_response = client.post(
            "/api/v1/auth/login",
            data={
                "username": test_user.email,
                "password": "TestPassword123"
            }
        )
        assert login_response.status_code == 200
        token = login_response.json()["access_token"]
        client.headers.update({"Authorization": f"Bearer {token}"})

        tool_config_yaml = """
version: 1
workflow_id: test-tool
workflow_name: Test Tool
workflow_description: Test tool with Jinja expressions
inputs:
  - name: s3_path
    desc: S3 Path
    type: String
    required: true
  - name: max_reads
    desc: Max Reads
    type: Integer
    default: 1000
help: Test tool
tags:
  - name: test
aws_batch:
  job_name: test-{{ s3_path.split('/')[-1] }}-{{ max_reads }}
  job_definition: test-def:1
  job_queue: test-queue
  command: run.sh {{ max_reads }}
  environment:
    - name: S3_PATH
      value: "{{ s3_path }}"
    - name: MAX_READS
      value: "{{ max_reads }}"
"""
        mock_s3_client.put_object(
            Bucket="test-tool-configs-bucket",
            Key="test-tool.yaml",
            Body=tool_config_yaml.encode("utf-8"),
        )

        # Mock batch client
        captured_submit_args = {}

        class MockBatchClient:
            def submit_job(self, **kwargs):
                captured_submit_args.update(kwargs)
                return {"jobId": "job-456", "jobName": kwargs["jobName"]}

        def mock_boto3_client(service_name, region_name=None):
            if service_name == "batch":
                return MockBatchClient()
            return None

        monkeypatch.setattr("boto3.client", mock_boto3_client)

        request_body = {
            "workflow_id": "test-tool",
            "run_id": "test-run-123",
            "inputs": {
                "s3_path": "s3://bucket/folder/subfolder/file.txt",
                "max_reads": 5000,
            },
        }

        response = client.post("/api/v1/runs/demultiplex", json=request_body)

        assert response.status_code == 200
        data = response.json()

        # Verify Jinja2 expression was evaluated correctly
        assert data["name"] == "test-file.txt-5000"
        assert data["command"] == "run.sh 5000"
        assert data["id"] == "job-456"
        assert data["user"] == test_user.username

        # Verify container overrides
        assert "containerOverrides" in captured_submit_args
        overrides = captured_submit_args["containerOverrides"]
        assert overrides["command"] == ["run.sh", "5000"]
        env_dict = {e["name"]: e["value"] for e in overrides["environment"]}
        assert env_dict["S3_PATH"] == "s3://bucket/folder/subfolder/file.txt"
        assert env_dict["MAX_READS"] == "5000"
        assert "NGS360_API_ENDPOINT" in env_dict

    def test_submit_job_tool_not_found(
        self, client: TestClient, test_user
    ):
        """Test job submission when workflow config doesn't exist"""
        # Log in user first
        login_response = client.post(
            "/api/v1/auth/login",
            data={
                "username": test_user.email,
                "password": "TestPassword123"
            }
        )
        assert login_response.status_code == 200
        token = login_response.json()["access_token"]
        client.headers.update({"Authorization": f"Bearer {token}"})

        request_body = {
            "workflow_id": "non-existent-tool",
            "run_id": "test-run",
            "inputs": {"param": "value"},
        }

        response = client.post(
            "/api/v1/runs/demultiplex", json=request_body
        )

        assert response.status_code == 404
        data = response.json()
        assert "not found" in data["detail"].lower()

    def test_submit_job_no_aws_batch_config(
        self, client: TestClient, mock_s3_client, test_user
    ):
        """Test job submission when tool has no AWS Batch configuration"""
        # Log in user first
        login_response = client.post(
            "/api/v1/auth/login",
            data={
                "username": test_user.email,
                "password": "TestPassword123"
            }
        )
        assert login_response.status_code == 200
        token = login_response.json()["access_token"]
        client.headers.update({"Authorization": f"Bearer {token}"})

        tool_config_yaml = """
version: 1
workflow_id: no-batch-tool
workflow_name: No Batch Tool
workflow_description: Tool without AWS Batch config
inputs:
  - name: input1
    desc: Input 1
    type: String
    required: true
help: Help text
tags:
  - name: test
"""
        mock_s3_client.put_object(
            Bucket="test-tool-configs-bucket",
            Key="no-batch-tool.yaml",
            Body=tool_config_yaml.encode("utf-8"),
        )

        request_body = {
            "workflow_id": "no-batch-tool",
            "run_id": "test-run",
            "inputs": {"input1": "value1"},
        }

        response = client.post("/api/v1/runs/demultiplex", json=request_body)

        assert response.status_code == 400
        data = response.json()
        assert "not configured for AWS Batch" in data["detail"]

    def test_submit_job_batch_client_error(
        self, client: TestClient, mock_s3_client, monkeypatch, test_user
    ):
        """Test job submission when AWS Batch client raises an error"""
        # Log in user first
        login_response = client.post(
            "/api/v1/auth/login",
            data={
                "username": test_user.email,
                "password": "TestPassword123"
            }
        )
        assert login_response.status_code == 200
        token = login_response.json()["access_token"]
        client.headers.update({"Authorization": f"Bearer {token}"})

        tool_config_yaml = """
version: 1
workflow_id: batch-error-tool
workflow_name: Batch Error Tool
workflow_description: Tool that will cause batch error
inputs:
  - name: input1
    desc: Input 1
    type: String
    required: true
help: Help text
tags:
  - name: test
aws_batch:
  job_name: test-job
  job_definition: test-def:1
  job_queue: test-queue
  command: run.sh
"""
        mock_s3_client.put_object(
            Bucket="test-tool-configs-bucket",
            Key="batch-error-tool.yaml",
            Body=tool_config_yaml.encode("utf-8"),
        )

        # Mock batch client that raises error
        from botocore.exceptions import ClientError

        class MockBatchClient:
            def submit_job(self, **kwargs):
                raise ClientError(
                    {
                        "Error": {
                            "Code": "InvalidParameterValueException",
                            "Message": "Invalid job definition",
                        }
                    },
                    "SubmitJob",
                )

        def mock_boto3_client(service_name, region_name=None):
            if service_name == "batch":
                return MockBatchClient()
            return None

        monkeypatch.setattr("boto3.client", mock_boto3_client)

        request_body = {
            "workflow_id": "batch-error-tool",
            "run_id": "test-run",
            "inputs": {"input1": "value1"},
        }

        response = client.post(
            "/api/v1/runs/demultiplex", json=request_body
        )

        assert response.status_code == 500
        data = response.json()
        assert "Failed to submit job" in data["detail"]

    def test_submit_job_with_empty_environment(
        self, client: TestClient, mock_s3_client, monkeypatch, test_user
    ):
        """Test job submission with no environment variables"""
        # Log in user first
        login_response = client.post(
            "/api/v1/auth/login",
            data={
                "username": test_user.email,
                "password": "TestPassword123"
            }
        )
        assert login_response.status_code == 200
        token = login_response.json()["access_token"]
        client.headers.update({"Authorization": f"Bearer {token}"})

        tool_config_yaml = """
version: 1
workflow_id: no-env-tool
workflow_name: No Environment Tool
workflow_description: Tool with no environment vars
inputs:
  - name: input1
    desc: Input 1
    type: String
    required: true
help: Help text
tags:
  - name: test
aws_batch:
  job_name: no-env-job
  job_definition: test-def:1
  job_queue: test-queue
  command: run.sh
"""
        mock_s3_client.put_object(
            Bucket="test-tool-configs-bucket",
            Key="no-env-tool.yaml",
            Body=tool_config_yaml.encode("utf-8"),
        )

        captured_submit_args = {}

        class MockBatchClient:
            def submit_job(self, **kwargs):
                captured_submit_args.update(kwargs)
                return {"jobId": "job-789", "jobName": kwargs["jobName"]}

        def mock_boto3_client(service_name, region_name=None):
            if service_name == "batch":
                return MockBatchClient()
            return None

        monkeypatch.setattr("boto3.client", mock_boto3_client)

        request_body = {
            "workflow_id": "no-env-tool",
            "run_id": "test-run",
            "inputs": {"input1": "value1"},
        }

        response = client.post("/api/v1/runs/demultiplex", json=request_body)

        assert response.status_code == 200
        data = response.json()
        assert data["id"] == "job-789"
        assert data["name"] == "no-env-job"
        assert data["user"] == test_user.username

        # Verify environment contains only the auto-injected API endpoint
        overrides = captured_submit_args["containerOverrides"]
        env_dict = {e["name"]: e["value"] for e in overrides["environment"]}
        assert len(overrides["environment"]) == 1
        assert "NGS360_API_ENDPOINT" in env_dict

    def test_submit_job_invalid_request_body(self, client: TestClient, test_user):
        """Test job submission with invalid request body"""
        # Log in user first
        login_response = client.post(
            "/api/v1/auth/login",
            data={
                "username": test_user.email,
                "password": "TestPassword123"
            }
        )
        assert login_response.status_code == 200
        token = login_response.json()["access_token"]
        client.headers.update({"Authorization": f"Bearer {token}"})

        # Missing required field 'inputs'
        invalid_body = {
            "workflow_id": "test-tool",
            "run_id": "test-run",
        }

        response = client.post("/api/v1/runs/demultiplex", json=invalid_body)

        assert response.status_code == 422  # Validation error

    def test_submit_job_with_complex_inputs(
        self, client: TestClient, mock_s3_client, monkeypatch, test_user
    ):
        """Test job submission with various input types"""
        # Log in user first
        login_response = client.post(
            "/api/v1/auth/login",
            data={
                "username": test_user.email,
                "password": "TestPassword123"
            }
        )
        assert login_response.status_code == 200
        token = login_response.json()["access_token"]
        client.headers.update({"Authorization": f"Bearer {token}"})

        tool_config_yaml = """
version: 1
workflow_id: complex-tool
workflow_name: Complex Tool
workflow_description: Tool with complex inputs
inputs:
  - name: string_input
    desc: String Input
    type: String
    required: true
  - name: int_input
    desc: Integer Input
    type: Integer
    required: true
  - name: bool_input
    desc: Boolean Input
    type: Boolean
    required: false
  - name: enum_input
    desc: Enum Input
    type: Enum
    options:
      - option1
      - option2
    required: true
help: Help text
tags:
  - name: test
aws_batch:
  job_name: complex-{{ string_input }}-{{ int_input }}
  job_definition: test-def:1
  job_queue: test-queue
  command: run.sh
  environment:
    - name: STRING_VAL
      value: "{{ string_input }}"
    - name: INT_VAL
      value: "{{ int_input }}"
    - name: BOOL_VAL
      value: "{{ bool_input }}"
    - name: ENUM_VAL
      value: "{{ enum_input }}"
"""
        mock_s3_client.put_object(
            Bucket="test-tool-configs-bucket",
            Key="complex-tool.yaml",
            Body=tool_config_yaml.encode("utf-8"),
        )

        captured_submit_args = {}

        class MockBatchClient:
            def submit_job(self, **kwargs):
                captured_submit_args.update(kwargs)
                return {"jobId": "job-complex", "jobName": kwargs["jobName"]}

        def mock_boto3_client(service_name, region_name=None):
            if service_name == "batch":
                return MockBatchClient()
            return None

        monkeypatch.setattr("boto3.client", mock_boto3_client)

        request_body = {
            "workflow_id": "complex-tool",
            "run_id": "test-run",
            "inputs": {
                "string_input": "test_string",
                "int_input": 42,
                "bool_input": True,
                "enum_input": "option2",
            },
        }

        response = client.post("/api/v1/runs/demultiplex", json=request_body)

        assert response.status_code == 200
        data = response.json()
        assert data["name"] == "complex-test_string-42"
        assert data["id"] == "job-complex"
        assert data["user"] == test_user.username

        # Verify environment variables have correct values
        overrides = captured_submit_args["containerOverrides"]
        env_dict = {e["name"]: e["value"] for e in overrides["environment"]}
        assert env_dict["STRING_VAL"] == "test_string"
        assert env_dict["INT_VAL"] == "42"
        assert env_dict["BOOL_VAL"] == "True"
        assert env_dict["ENUM_VAL"] == "option2"


class TestInterpolateFunction:
    """Test the interpolate helper function"""

    def test_interpolate_simple_substitution(self):
        """Test simple variable substitution"""
        from api.runs.services import interpolate

        template = "Hello {{ name }}"
        inputs = {"name": "World"}
        result = interpolate(template, inputs)
        assert result == "Hello World"

    def test_interpolate_multiple_variables(self):
        """Test multiple variable substitution"""
        from api.runs.services import interpolate

        template = "{{ greeting }} {{ name }}, you are {{ age }} years old"
        inputs = {"greeting": "Hello", "name": "Alice", "age": 30}
        result = interpolate(template, inputs)
        assert result == "Hello Alice, you are 30 years old"

    def test_interpolate_with_expression(self):
        """Test Jinja2 expressions"""
        from api.runs.services import interpolate

        template = "Last part: {{ path.split('/')[-1] }}"
        inputs = {"path": "s3://bucket/folder/file.txt"}
        result = interpolate(template, inputs)
        assert result == "Last part: file.txt"

    def test_interpolate_strips_whitespace(self):
        """Test that result is stripped of leading/trailing whitespace"""
        from api.runs.services import interpolate

        template = "  {{ value }}  "
        inputs = {"value": "test"}
        result = interpolate(template, inputs)
        assert result == "test"  # Whitespace stripped from rendered output

    def test_interpolate_with_missing_variable(self):
        """Test behavior when variable is missing"""
        from api.runs.services import interpolate

        template = "Hello {{ missing_var }}"
        inputs = {"name": "World"}

        # Jinja2 by default renders undefined variables as empty strings
        # in sandboxed mode
        result = interpolate(template, inputs)
        # The sandboxed environment should handle missing variables
        # gracefully
        assert "Hello" in result
