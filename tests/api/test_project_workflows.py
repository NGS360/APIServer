"""
Project workflows: create, add version, copy, update, disconnect, and reads.

Engine registration is replaced by a fake that records each call, so the tests
can check which version was registered against which engine workflow. A failure
in the fake exercises the 502 path.

RBAC_MODE is `enforce` in tests unless a test overrides it, so refusals are 403s.
"""
import gzip
import uuid
from types import SimpleNamespace

import pytest
from sqlmodel import select

from api.project.models import (
    Project, ProjectWorkflow, ProjectWorkflowAttribute, WorkflowVersion, WorkflowVersionAttribute,
)
from api.rbac.models import GrantSource, ProjectMember, Role
from api.auth.models import User

CREATE_URL = "/api/v1/projects/{project_id}/workflows"
VERSIONS_URL = "/api/v1/projects/{project_id}/workflows/{workflow_id}/versions"
COPY_URL = "/api/v1/projects/{project_id}/workflows/copy"
UPDATE_URL = "/api/v1/projects/{project_id}/workflows/{workflow_id}/update"
DISCONNECT_URL = "/api/v1/projects/{project_id}/workflows/{workflow_id}/disconnect"
WORKFLOW_URL = "/api/v1/workflows/{workflow_id}"
VERSION_URL = "/api/v1/workflows/{workflow_id}/{version}"


def make_project(session, suffix: str) -> SimpleNamespace:
    """
    A project, returned as plain values. A service rollback expires ORM objects
    held by the test, and reading them afterwards can fail.
    """
    project = Project(
        project_id=f"P-20260201-{suffix}",
        name=f"Project {suffix}",
        created_by="someone-else",
    )
    session.add(project)
    session.commit()
    session.refresh(project)
    return SimpleNamespace(id=project.id, project_id=project.project_id)


def make_reference_in_db(session, project, name: str = "germline") -> ProjectWorkflow:
    """ A reference workflow with one version, written directly (no client, no engine). """
    workflow = ProjectWorkflow(project_id=project.project_id, name=name, created_by="author")
    session.add(workflow)
    session.flush()
    session.add(WorkflowVersion(
        workflow_id=workflow.id, version=1, definition_uri="",
        body=gzip.compress(b"v1"), created_by="author",
    ))
    session.commit()
    session.refresh(workflow)
    return workflow


def grant_project_role(session, project: Project, username: str, role_name: str):
    user = session.exec(select(User).where(User.username == username)).one()
    role = session.exec(select(Role).where(Role.name == role_name)).one()
    session.add(ProjectMember(project_id=project.id, user_id=user.id,
                              role_id=role.id, source=GrantSource.MANUAL))
    session.commit()


def versions_of(session, workflow_id) -> list[WorkflowVersion]:
    session.expire_all()
    return list(session.exec(
        select(WorkflowVersion)
        .where(WorkflowVersion.workflow_id == uuid.UUID(str(workflow_id)))
        .order_by(WorkflowVersion.version)
    ).all())


def workflows_in(session, project: Project) -> list[ProjectWorkflow]:
    session.expire_all()
    return list(session.exec(
        select(ProjectWorkflow).where(ProjectWorkflow.project_id == project.project_id)
    ).all())


def create_reference(client, project: Project, name: str = "germline", body: str = "v1") -> dict:
    response = client.post(
        CREATE_URL.format(project_id=project.project_id),
        json={"name": name, "body": body},
    )
    assert response.status_code == 201, response.text
    return response.json()


def add_version(client, project: Project, workflow_id: str, body: str) -> dict:
    response = client.post(
        VERSIONS_URL.format(project_id=project.project_id, workflow_id=workflow_id),
        json={"body": body},
    )
    assert response.status_code == 201, response.text
    return response.json()


def copy_into(client, target: Project, source_id: str, name: str | None = None):
    body = {"source_workflow_id": source_id}
    if name is not None:
        body["name"] = name
    return client.post(COPY_URL.format(project_id=target.project_id), json=body)


@pytest.fixture(name="engine_calls")
def engine_calls_fixture(monkeypatch):
    """Replace engine registration with a recording fake. Returns the list of calls."""
    calls = []

    def fake_register(**kwargs):
        calls.append(kwargs)
        return f"engine-{kwargs['workflow_version_id']}"

    monkeypatch.setattr("api.project.services.post_workflow_to_lambda", fake_register)
    return calls


@pytest.fixture(name="contributor_client")
def contributor_client_fixture(client_with_permissions):
    """Holds no global permissions; gets workflow:create only through a project role."""
    return client_with_permissions(frozenset(), username="contrib")


class TestCreate:

    def test_create_makes_version_1_and_registers_it_as_a_new_engine_workflow(
        self, session, client, engine_calls,
    ):
        project = make_project(session, "C001")

        body = create_reference(client, project)

        assert body["source_workflow_id"] is None
        assert [v["version"] for v in body["versions"]] == [1]
        [stored] = versions_of(session, body["id"])
        assert stored.external_engine_workflow_id == f"engine-{stored.id}"
        assert body["versions"][0]["external_engine_workflow_id"] == f"engine-{stored.id}"
        assert len(engine_calls) == 1
        assert engine_calls[0]["first_engine_workflow_id"] is None

    def test_description_and_workflow_attributes_are_stored_and_returned(
        self, session, client, engine_calls,
    ):
        project = make_project(session, "C002")

        response = client.post(
            CREATE_URL.format(project_id=project.project_id),
            json={
                "name": "germline",
                "body": "v1",
                "description": "Germline calling",
                "attributes": [{"key": "owner", "value": "NGS360"}],
            },
        )

        assert response.status_code == 201, response.text
        body = response.json()
        assert body["description"] == "Germline calling"
        assert body["attributes"] == [{"key": "owner", "value": "NGS360"}]
        [stored] = workflows_in(session, project)
        session.expire_all()
        attrs = session.exec(
            select(ProjectWorkflowAttribute).where(
                ProjectWorkflowAttribute.projectworkflow_id == stored.id
            )
        ).all()
        assert [(a.key, a.value) for a in attrs] == [("owner", "NGS360")]

    def test_duplicate_workflow_attribute_keys_are_400_and_create_nothing(
        self, session, client, engine_calls,
    ):
        project = make_project(session, "C005")

        response = client.post(
            CREATE_URL.format(project_id=project.project_id),
            json={
                "name": "germline",
                "body": "v1",
                "attributes": [{"key": "owner", "value": "a"}, {"key": "Owner", "value": "b"}],
            },
        )

        assert response.status_code == 400
        assert workflows_in(session, project) == []
        assert engine_calls == []

    def test_a_duplicate_name_is_409(self, session, client, engine_calls):
        project = make_project(session, "C003")
        create_reference(client, project)

        response = client.post(
            CREATE_URL.format(project_id=project.project_id),
            json={"name": "germline", "body": "other"},
        )

        assert response.status_code == 409
        assert len(workflows_in(session, project)) == 1

    def test_a_failed_registration_creates_nothing(
        self, session, client, monkeypatch,
    ):
        project = make_project(session, "C004")

        def fail(**_kwargs):
            raise RuntimeError("lambda unavailable")

        monkeypatch.setattr("api.project.services.post_workflow_to_lambda", fail)
        response = client.post(
            CREATE_URL.format(project_id=project.project_id),
            json={"name": "germline", "body": "v1"},
        )

        assert response.status_code == 502
        assert workflows_in(session, project) == []
        assert session.exec(select(WorkflowVersion)).first() is None


class TestAddVersion:

    def test_a_new_version_is_numbered_after_the_latest_and_registers_against_version_1(
        self, session, client, engine_calls,
    ):
        project = make_project(session, "V001")
        ref = create_reference(client, project)

        added = add_version(client, project, ref["id"], "v2")

        assert added["version"] == 2
        assert added["workflow_id"] == ref["id"]
        first_version = versions_of(session, ref["id"])[0]
        assert engine_calls[-1]["first_engine_workflow_id"] == f"engine-{first_version.id}"

    def test_a_version_for_a_workflow_in_another_project_is_404(
        self, session, client, engine_calls,
    ):
        owner = make_project(session, "V002")
        other = make_project(session, "V003")
        ref = create_reference(client, owner)

        response = client.post(
            VERSIONS_URL.format(project_id=other.project_id, workflow_id=ref["id"]),
            json={"body": "v2"},
        )

        assert response.status_code == 404


class TestCopy:

    def test_a_copy_carries_every_version_with_the_same_numbers(
        self, session, client, engine_calls,
    ):
        ref_project = make_project(session, "K001")
        target = make_project(session, "K002")
        ref = create_reference(client, ref_project)
        add_version(client, ref_project, ref["id"], "v2")
        add_version(client, ref_project, ref["id"], "v3")
        source_versions = versions_of(session, ref["id"])
        engine_calls.clear()

        response = copy_into(client, target, ref["id"])

        assert response.status_code == 201, response.text
        copy = response.json()
        assert copy["source_workflow_id"] == ref["id"]
        assert [v["version"] for v in copy["versions"]] == [1, 2, 3]
        copied = versions_of(session, copy["id"])
        assert [v.source_version_id for v in copied] == [v.id for v in source_versions]
        # First copied version creates the engine workflow; the rest are versions of it.
        assert len(engine_calls) == 3
        assert engine_calls[0]["first_engine_workflow_id"] is None
        first_engine = f"engine-{copied[0].id}"
        assert engine_calls[1]["first_engine_workflow_id"] == first_engine
        assert engine_calls[2]["first_engine_workflow_id"] == first_engine

    def test_a_copy_keeps_the_description_and_workflow_attributes(
        self, session, client, engine_calls,
    ):
        ref_project = make_project(session, "K005")
        target = make_project(session, "K006")
        ref = client.post(
            CREATE_URL.format(project_id=ref_project.project_id),
            json={"name": "germline", "body": "v1", "description": "Germline calling",
                  "attributes": [{"key": "owner", "value": "NGS360"}]},
        ).json()

        copy = copy_into(client, target, ref["id"]).json()

        assert copy["description"] == "Germline calling"
        assert copy["attributes"] == [{"key": "owner", "value": "NGS360"}]

    def test_a_copy_keeps_version_attributes(self, session, client, engine_calls):
        ref_project = make_project(session, "K003")
        target = make_project(session, "K004")
        response = client.post(
            CREATE_URL.format(project_id=ref_project.project_id),
            json={"name": "germline", "body": "v1",
                  "version_attributes": [{"key": "container", "value": "img:1"}]},
        )
        ref = response.json()

        copy = copy_into(client, target, ref["id"]).json()

        [copied] = versions_of(session, copy["id"])
        session.expire_all()
        attrs = session.exec(
            select(WorkflowVersionAttribute).where(
                WorkflowVersionAttribute.workflow_version_id == copied.id
            )
        ).all()
        assert [(a.key, a.value) for a in attrs] == [("container", "img:1")]

    def test_copying_again_returns_the_existing_linked_copy(
        self, session, client, engine_calls,
    ):
        ref_project = make_project(session, "K005")
        target = make_project(session, "K006")
        ref = create_reference(client, ref_project)
        first = copy_into(client, target, ref["id"]).json()
        calls_before = len(engine_calls)

        second = copy_into(client, target, ref["id"])

        assert second.status_code == 200, second.text
        assert second.json()["id"] == first["id"]
        assert len(workflows_in(session, target)) == 1
        assert len(engine_calls) == calls_before

    def test_a_same_named_workflow_not_linked_to_the_source_is_409(
        self, session, client, engine_calls,
    ):
        ref_project = make_project(session, "K007")
        target = make_project(session, "K008")
        ref = create_reference(client, ref_project)
        by_hand = create_reference(client, target)  # same name, unrelated workflow

        response = copy_into(client, target, ref["id"])

        assert response.status_code == 409
        assert by_hand["source_workflow_id"] is None
        assert [v.version for v in versions_of(session, by_hand["id"])] == [1]

    def test_copying_over_a_disconnected_copy_is_409(self, session, client, engine_calls):
        ref_project = make_project(session, "K009")
        target = make_project(session, "K010")
        ref = create_reference(client, ref_project)
        copy = copy_into(client, target, ref["id"]).json()
        client.post(DISCONNECT_URL.format(project_id=target.project_id, workflow_id=copy["id"]))

        response = copy_into(client, target, ref["id"])

        assert response.status_code == 409

    def test_a_name_in_the_target_is_used_when_given(self, session, client, engine_calls):
        ref_project = make_project(session, "K011")
        target = make_project(session, "K012")
        ref = create_reference(client, ref_project)

        response = copy_into(client, target, ref["id"], name="germline-prod")

        assert response.status_code == 201
        assert response.json()["name"] == "germline-prod"

    def test_copying_needs_read_access_to_the_source_project(
        self, session, contributor_client, engine_calls,
    ):
        ref_project = make_project(session, "K013")
        target = make_project(session, "K014")
        grant_project_role(session, target, "contrib", "project_contributor")
        ref = make_reference_in_db(session, ref_project)

        response = copy_into(contributor_client, target, str(ref.id))

        assert response.status_code == 403
        assert workflows_in(session, target) == []

    def test_an_engine_failure_partway_through_leaves_no_copy(
        self, session, client, monkeypatch,
    ):
        ref_project = make_project(session, "K015")
        target = make_project(session, "K016")
        ref = create_reference(client, ref_project)
        add_version(client, ref_project, ref["id"], "v2")
        calls = []

        def fail_second(**kwargs):
            calls.append(kwargs)
            if len(calls) == 2:
                raise RuntimeError("lambda unavailable")
            return f"engine-{kwargs['workflow_version_id']}"

        monkeypatch.setattr("api.project.services.post_workflow_to_lambda", fail_second)
        response = copy_into(client, target, ref["id"])

        assert response.status_code == 502
        assert workflows_in(session, target) == []
        # Only the reference's own versions remain.
        leftovers = session.exec(
            select(WorkflowVersion).where(
                WorkflowVersion.workflow_id != uuid.UUID(ref["id"])
            )
        ).all()
        assert leftovers == []


class TestUpdate:

    def test_an_update_copies_only_the_new_versions_and_keeps_the_id_and_link(
        self, session, client, engine_calls,
    ):
        ref_project = make_project(session, "U001")
        target = make_project(session, "U002")
        ref = create_reference(client, ref_project)
        copy = copy_into(client, target, ref["id"]).json()
        new_ref_version = add_version(client, ref_project, ref["id"], "v2")
        engine_calls.clear()

        response = client.post(UPDATE_URL.format(project_id=target.project_id, workflow_id=copy["id"]))

        assert response.status_code == 200, response.text
        updated = response.json()
        assert updated["id"] == copy["id"]
        assert updated["source_workflow_id"] == ref["id"]
        assert [v["version"] for v in updated["versions"]] == [1, 2]
        new_copy = versions_of(session, copy["id"])[1]
        assert new_copy.source_version_id == uuid.UUID(new_ref_version["id"])
        assert len(engine_calls) == 1
        assert engine_calls[0]["first_engine_workflow_id"] == f"engine-{versions_of(session, copy['id'])[0].id}"

    def test_the_copy_stays_on_its_version_until_it_is_updated(
        self, session, client, engine_calls,
    ):
        ref_project = make_project(session, "U003")
        target = make_project(session, "U004")
        ref = create_reference(client, ref_project)
        copy = copy_into(client, target, ref["id"]).json()
        add_version(client, ref_project, ref["id"], "v2")

        current = client.get(WORKFLOW_URL.format(workflow_id=copy["id"])).json()

        assert max(v["version"] for v in current["versions"]) == 1

    def test_updates_can_be_repeated_while_linked(self, session, client, engine_calls):
        ref_project = make_project(session, "U005")
        target = make_project(session, "U006")
        ref = create_reference(client, ref_project)
        copy = copy_into(client, target, ref["id"]).json()
        url = UPDATE_URL.format(project_id=target.project_id, workflow_id=copy["id"])

        add_version(client, ref_project, ref["id"], "v2")
        client.post(url)
        add_version(client, ref_project, ref["id"], "v3")
        response = client.post(url)

        assert [v["version"] for v in response.json()["versions"]] == [1, 2, 3]
        assert response.json()["source_workflow_id"] == ref["id"]

    def test_an_update_when_already_current_does_nothing(self, session, client, engine_calls):
        ref_project = make_project(session, "U007")
        target = make_project(session, "U008")
        ref = create_reference(client, ref_project)
        copy = copy_into(client, target, ref["id"]).json()
        engine_calls.clear()

        response = client.post(UPDATE_URL.format(project_id=target.project_id, workflow_id=copy["id"]))

        assert response.status_code == 200
        assert len(versions_of(session, copy["id"])) == 1
        assert engine_calls == []

    def test_an_update_is_refused_after_disconnect(self, session, client, engine_calls):
        ref_project = make_project(session, "U009")
        target = make_project(session, "U010")
        ref = create_reference(client, ref_project)
        copy = copy_into(client, target, ref["id"]).json()
        client.post(DISCONNECT_URL.format(project_id=target.project_id, workflow_id=copy["id"]))
        add_version(client, ref_project, ref["id"], "v2")

        response = client.post(UPDATE_URL.format(project_id=target.project_id, workflow_id=copy["id"]))

        assert response.status_code == 409
        assert len(versions_of(session, copy["id"])) == 1


class TestDisconnect:

    def test_disconnect_keeps_the_versions_and_the_id(self, session, client, engine_calls):
        ref_project = make_project(session, "D001")
        target = make_project(session, "D002")
        ref = create_reference(client, ref_project)
        copy = copy_into(client, target, ref["id"]).json()

        response = client.post(DISCONNECT_URL.format(project_id=target.project_id, workflow_id=copy["id"]))

        assert response.status_code == 200
        assert response.json()["id"] == copy["id"]
        assert response.json()["source_workflow_id"] is None
        assert [v.version for v in versions_of(session, copy["id"])] == [1]

    def test_disconnecting_twice_is_a_no_op(self, session, client, engine_calls):
        ref_project = make_project(session, "D003")
        target = make_project(session, "D004")
        ref = create_reference(client, ref_project)
        copy = copy_into(client, target, ref["id"]).json()
        url = DISCONNECT_URL.format(project_id=target.project_id, workflow_id=copy["id"])

        client.post(url)
        response = client.post(url)

        assert response.status_code == 200
        assert response.json()["source_workflow_id"] is None


class TestReadVersion:

    def test_a_version_is_read_by_its_number(self, session, client, engine_calls):
        project = make_project(session, "R001")
        ref = create_reference(client, project)
        add_version(client, project, ref["id"], "v2")

        response = client.get(VERSION_URL.format(workflow_id=ref["id"], version=2))

        assert response.status_code == 200
        assert response.json()["version"] == 2

    def test_a_missing_version_is_404(self, session, client, engine_calls):
        project = make_project(session, "R002")
        ref = create_reference(client, project)

        response = client.get(VERSION_URL.format(workflow_id=ref["id"], version=99))

        assert response.status_code == 404


class TestReadVersionById:

    def test_a_version_is_read_by_its_id_with_its_engine_id(self, session, client, engine_calls):
        project = make_project(session, "B001")
        ref = create_reference(client, project)
        version_id = ref["versions"][0]["id"]

        response = client.get(f"/api/v1/workflows/versions/{version_id}")

        assert response.status_code == 200, response.text
        assert response.json()["id"] == version_id
        assert response.json()["external_engine_workflow_id"] == f"engine-{version_id}"

    def test_an_unknown_version_id_is_404(self, session, client, engine_calls):
        response = client.get(f"/api/v1/workflows/versions/{uuid.uuid4()}")

        assert response.status_code == 404
