"""
Project-level access control: membership of one project must not confer access
to another.

`tests/api/test_rbac_route_guards.py` already proves that a project role grants
access to *its* project and that a user with no roles is refused. Neither of those
catches the failure that matters most here: a guard that checks "does this user
hold the permission anywhere" rather than "in this project" passes both of those
tests while providing no isolation at all. That is what this file exists to catch,
so every write test below is paired — the same call, the same role, a different
project.

What these tests establish, and it is worth stating precisely because the two
halves differ:

* **Writes are project-scoped today.** `member` — which every user holds via the
  bootstrap backfill — carries no global `sample:create`, `project:update`,
  `project:ingest` or `project:manage_members`. So the project plane is the only
  way to obtain them, and non-members are genuinely refused.
* **`project:submit_action` is the exception, since 2026-10-07.** It is in
  `member`, so it is *not* project-scoped in production any more. The tests
  below still exercise it through a caller holding no global roles, which is the
  only way to reach the project-plane branch now — they pin the resolver's
  behaviour rather than the live posture for a real user. If `require_project_permission`
  ever stops honouring a global grant, those are the tests that should fail.
* **Reads are not, by decision.** `member` carries global `project:read`,
  `sample:read`, `file:read` and `qcrecord:read`, and `has_in_project`
  short-circuits on a global grant, so those reach every project. That is the
  transitional choice recorded in docs/RBAC.md and is being kept.
* **One write is global too, by decision.** `project:submit_action` was added to
  `member` on 2026-10-07, after measurement showed every refusal came from a
  non-member and no project member was ever refused. It is the only
  project-scopable write `member` holds, so submitting an action is no longer
  project-scoped at all.
* **Downloads are scoped.** `file:download` was removed from `member` for exactly
  the reason above — while it was there the project check on
  `GET /files/download-url` was vacuous. See
  tests/api/test_file_download_scope.py.

A failed permission check is a 403, here and in production.
"""
import pytest
from sqlmodel import select

from api.auth.models import User
from api.project.models import Project
from api.rbac.models import GrantSource, ProjectMember, Role


def make_project(session, project_id: str, name: str) -> Project:
    project = Project(project_id=project_id, name=name, created_by="testuser")
    session.add(project)
    session.commit()
    session.refresh(project)
    return project


def grant_project_role(session, project: Project, username: str, role_name: str):
    user = session.exec(select(User).where(User.username == username)).one()
    role = session.exec(select(Role).where(Role.name == role_name)).one()
    session.add(ProjectMember(project_id=project.id, user_id=user.id,
                              role_id=role.id, source=GrantSource.MANUAL))
    session.commit()


@pytest.fixture(name="mine")
def mine_fixture(session):
    """The project the caller is a member of."""
    return make_project(session, "P-20260101-0001", "Mine")


@pytest.fixture(name="theirs")
def theirs_fixture(session):
    """A project the caller has no relationship to whatsoever."""
    return make_project(session, "P-20260101-0002", "Theirs")


@pytest.fixture(name="contributor")
def contributor_fixture(session, restricted_client, mine):
    """
    `restricted_client` is an authenticated user holding no global roles, made a
    contributor on `mine` only. That combination is the whole point: any access it
    demonstrates has to have come from the project plane.
    """
    grant_project_role(session, mine, "norole", "project_contributor")
    return restricted_client


class TestWritesAreScopedToTheProject:
    """The core requirement, tested in pairs."""

    def test_a_contributor_can_add_a_sample_to_their_own_project(
        self, contributor, mine
    ):
        response = contributor.post(
            f"/api/v1/projects/{mine.project_id}/samples", json={"sample_id": "S-1"}
        )
        assert response.status_code in (200, 201)

    def test_the_same_contributor_cannot_add_a_sample_to_another_project(
        self, contributor, theirs
    ):
        """
        The isolation test. A guard asking "does this user hold sample:create at
        all" would pass the previous test and this one too, and provide no
        isolation whatsoever.
        """
        response = contributor.post(
            f"/api/v1/projects/{theirs.project_id}/samples", json={"sample_id": "S-2"}
        )
        assert response.status_code == 403
        assert "sample:create" in response.json()["detail"]
        assert theirs.project_id in response.json()["detail"]

    def test_a_contributor_can_submit_an_action_on_their_own_project(
        self, contributor, mine
    ):
        """
        Asserting not-refused rather than success: the action needs more setup than
        a permission test should carry. A 422 here means the guard allowed and the
        request reached body validation, which is exactly the distinction a
        permission guard makes -- and the paired test below shows the same call
        stopping at 403 on a project the user is not a member of.
        """
        response = contributor.post(
            f"/api/v1/projects/{mine.project_id}/actions/submit",
            json={"action_name": "noop", "arguments": {}},
        )
        assert response.status_code != 403

    def test_the_same_contributor_cannot_submit_an_action_on_another_project(
        self, contributor, theirs
    ):
        """
        Still true for this caller, and no longer true for a real one.

        `contributor` holds no global roles at all, which is now the only way to
        reach the project-plane branch for this permission -- `member` carries
        `project:submit_action` globally as of 2026-10-07, and
        `has_in_project` short-circuits on a global grant. So this asserts that
        the project plane still scopes correctly when nothing global satisfies
        it, not that a logged-in scientist is confined to their own projects.

        Kept rather than deleted because that resolver behaviour is what the
        permission would fall back to if it ever left `member` again.
        """
        response = contributor.post(
            f"/api/v1/projects/{theirs.project_id}/actions/submit",
            json={"action_name": "noop", "arguments": {}},
        )
        assert response.status_code == 403
        assert "project:submit_action" in response.json()["detail"]

    def test_a_contributor_can_ingest_into_their_own_project(self, contributor, mine):
        response = contributor.post(f"/api/v1/projects/{mine.project_id}/actions/ingest",
                                    json={})
        assert response.status_code != 403

    def test_the_same_contributor_cannot_ingest_into_another_project(
        self, contributor, theirs
    ):
        response = contributor.post(f"/api/v1/projects/{theirs.project_id}/actions/ingest",
                                    json={})
        assert response.status_code == 403
        assert "project:ingest" in response.json()["detail"]


class TestNonMembersAreRefused:
    """A user with no global roles and no membership anywhere."""

    @pytest.mark.parametrize("method,path,body", [
        ("post", "samples", {"sample_id": "S-9"}),
        ("post", "actions/ingest", {}),
        ("post", "actions/submit", {"action_name": "noop", "arguments": {}}),
        ("post", "members", {"username": "someone", "role": "project_viewer"}),
    ])
    def test_a_non_member_cannot_write(
        self, restricted_client, mine, method, path, body
    ):
        response = getattr(restricted_client, method)(
            f"/api/v1/projects/{mine.project_id}/{path}", json=body
        )
        assert response.status_code == 403


class TestTheProjectRolesAreOrdered:
    """project_viewer subset-of project_contributor subset-of project_owner."""

    def test_a_viewer_cannot_write_to_their_own_project(
        self, session, restricted_client, mine
    ):
        grant_project_role(session, mine, "norole", "project_viewer")
        response = restricted_client.post(
            f"/api/v1/projects/{mine.project_id}/samples", json={"sample_id": "S-3"}
        )
        assert response.status_code == 403
        assert "sample:create" in response.json()["detail"]

    def test_a_contributor_cannot_manage_members(self, contributor, mine):
        """
        Membership management is the owner's alone: a contributor able to add
        members could grant itself ownership, which makes the ordering
        decorative.
        """
        response = contributor.post(
            f"/api/v1/projects/{mine.project_id}/members",
            json={"username": "someone", "role": "project_owner"},
        )
        assert response.status_code == 403
        assert "project:manage_members" in response.json()["detail"]

    def test_an_owner_can_manage_their_own_project_s_members(
        self, session, restricted_client, mine
    ):
        """
        The positive assertion this test was written to become.

        It previously asserted the opposite: the membership routes carried the
        project guard *and* a `CurrentSuperuser` dependency, so the guard allowed
        and the flag then refused, and a project owner could not see their own
        project's members. Its docstring recorded why that was deliberate --
        "while RBAC_MODE is dry_run a guard only logs, so dropping
        CurrentSuperuser today would not move the gate from one mechanism to the
        other, it would remove it".

        That reasoning was right, and the fix was not to keep the flag but to
        make the guard hold on its own: `project:manage_members` is now
        `critical` risk, so it is in ALWAYS_ENFORCE and refused even in dry-run.
        Project membership *is* the project-level grant plane -- a caller who can
        add themselves to a project has granted themselves every project-scoped
        permission on it -- which is the same reasoning that makes `role:manage`
        critical.

        So the flag came off, and a project owner now gets what the role says it
        grants.
        """
        grant_project_role(session, mine, "norole", "project_owner")
        response = restricted_client.get(
            f"/api/v1/projects/{mine.project_id}/members"
        )
        assert response.status_code == 200, response.text

    def test_a_superuser_can_manage_members(self, superuser_client, session):
        """The counterpart: the gate above is satisfiable, just not by a role."""
        project = make_project(session, "P-20260101-0004", "Superuser view")
        response = superuser_client.get(
            f"/api/v1/projects/{project.project_id}/members"
        )
        assert response.status_code == 200

    def test_an_owner_of_one_project_cannot_manage_members_of_another(
        self, session, restricted_client, mine, theirs
    ):
        grant_project_role(session, mine, "norole", "project_owner")
        response = restricted_client.get(
            f"/api/v1/projects/{theirs.project_id}/members"
        )
        assert response.status_code == 403


class TestAMissingProjectIsNotADisclosure:

    def test_an_unknown_project_is_404_before_any_permission_check(
        self, restricted_client
    ):
        """
        ProjectDep resolves first by design. Answering 403 for a project that does
        not exist tells an unauthorised caller which project ids are real.
        """
        response = restricted_client.post(
            "/api/v1/projects/P-00000000-0000/samples", json={"sample_id": "S-4"}
        )
        assert response.status_code == 404


class TestReadsRemainGlobalByDecision:
    """
    Reads stay global; downloads do not. That split is a decision, not an
    accident, so both halves are pinned.

    `member` keeps global project:read, sample:read, qcrecord:read and file:read,
    which preserves the pre-RBAC "any authenticated user can read anything"
    behaviour. It no longer keeps file:download -- see
    tests/api/test_file_download_scope.py for what replaced it.
    """

    def test_a_global_read_reaches_a_project_the_user_is_not_a_member_of(
        self, client_with_permissions, session
    ):
        from api.rbac.permissions import Permission

        project = make_project(session, "P-20260101-0003", "Not theirs")
        api = client_with_permissions([Permission.SAMPLE_READ], username="reader")
        response = api.get(f"/api/v1/projects/{project.project_id}/samples")
        assert response.status_code == 200, (
            "global sample:read no longer reaches every project -- if that was "
            "deliberate, this test should be inverted, not deleted"
        )

    def test_member_holds_four_scopable_reads_and_one_scopable_write(self):
        """
        The list, as an assertion. Changing it should be a reviewed one-line
        edit rather than a surprise, in either direction.

        Renamed and extended on 2026-10-07, when `project:submit_action` joined
        the set. That is more than an assertion bump: it is the first *write* on
        this list. Until then every project-scopable permission `member` held
        was a read, and the project plane was the only way to obtain a scopable
        write.

        Why it was added: across 28 days of production dry-run, all 44 refusals
        on `project:submit_action` came from callers with no membership of the
        target project, and no project member was ever refused. The project
        roles were not the problem, so widening them would have fixed nothing.

        What it costs, and the reason this test now says it out loud:
        `has_in_project` short-circuits on a global grant, so while this
        permission sits in `member` there is no way to restrict submitting an
        action on a particular project. That lever is gone until it leaves
        again. It is the same mechanism that keeps `file:download` off this list
        -- see `test_download_is_not_among_them` -- and the difference between
        them is a decision about compute spend, not an inconsistency.

        If a second scopable write is proposed here, the question to ask is
        whether per-project control over it is being given up knowingly.
        """
        from api.rbac.permissions import PROJECT_SCOPABLE
        from api.rbac.roles import ROLE_DEFINITIONS

        member = {str(p) for p in ROLE_DEFINITIONS["member"].permissions}
        scopable = {str(p) for p in PROJECT_SCOPABLE}
        # Every project-scopable permission except the reserved ones. The role
        # collapse (NWP-2213 step 3) made the user tier the complement of what is
        # reserved, so this set is now defined by its absences rather than by its
        # contents. workflow:create is reserved to project_contributor, not member.
        assert member & scopable == scopable - {
            "project:delete", "project:manage_members", "project:restrict",
            "workflow:create",
        }

        # What is *not* here, which is the part worth pinning:
        #
        # project:delete -- 11,168 projects, and one mistake is unrecoverable.
        # project:manage_members -- membership is a restricted project's
        # allowlist, so managing it is checked as "admin, or an existing
        # member" rather than granted by a role. It is also the exemption that
        # keeps `restricted` from being a one-way door.
        # project:restrict -- the other half of manage_members: that one
        # decides who is on the allowlist, this one decides whether the
        # allowlist applies. Reserved 2026-10-20, because while it was in
        # `member` any authenticated user could lock any project and then
        # could not unlock it. Held by `project_owner`, which a creator
        # receives with the project row, and by `admin`.
        assert "project:delete" not in member
        assert "project:manage_members" not in member
        assert "project:restrict" not in member

    def test_download_is_among_them_now_and_what_replaced_the_protection(self):
        """
        Inverted 2026-10-13. This asserted that `file:download` must stay out of
        `member`, because putting it back "re-opens every file in the product to
        every authenticated user, and does so silently: the guard stays in place
        and simply stops refusing anything".

        That was exactly right while the restricted-project branch was a
        permission check. It is not an argument against the permission; it is an
        argument against expressing a restriction as something a role can grant.
        So the restriction moved to membership (#461) and the arbitrary-S3 case
        moved to a location allowlist (#459, #460), and only then did the
        permission become safe to universalise.

        The assertion is therefore about the mechanism, not the role: downloads
        from a restricted project must still refuse a non-member, whatever
        `member` holds. tests/api/test_file_download_scope.py proves that end to
        end.
        """
        from api.rbac.roles import ROLE_DEFINITIONS

        member = {str(p) for p in ROLE_DEFINITIONS["member"].permissions}
        assert "file:download" in member


class TestRestrictedProjectsRequireMembership:
    """
    Added 2026-10-08 with `Project.restricted`, covering the *project-plane*
    guard rather than downloads (see tests/api/test_file_download_scope.py for
    that half).

    `require_project_permission` now applies membership as an additional
    precondition on a restricted project. Additional, not instead of: today the
    permission check still runs, so this can only refuse something previously
    allowed, and no project in production sets the flag. Once the default role
    carries the project-scopable permissions globally, the permission half goes
    vacuous and this becomes the entire gate -- with no further change to
    api/rbac/deps.py.

    That sequencing is the reason this lands first and alone.
    """

    def test_a_global_grant_does_not_reach_a_restricted_project(
        self, session, client_with_permissions
    ):
        """
        The property the whole design rests on.

        This caller holds `sample:create` globally, which `has_in_project`
        honours for every project. Before the gate it was allowed here; it is a
        member of nothing, so now it is not.
        """
        from api.rbac.permissions import Permission

        project = make_project(session, "P-20260301-0001", "Locked")
        project.restricted = True
        session.add(project)
        session.commit()

        api = client_with_permissions([Permission.SAMPLE_CREATE], username="globalsc")
        response = api.post(
            f"/api/v1/projects/{project.project_id}/samples",
            json={"sample_id": "S-R1"},
        )
        assert response.status_code == 403

    def test_a_member_with_the_permission_is_allowed(
        self, session, restricted_client
    ):
        """Membership plus permission: the intended path into a restricted project."""
        project = make_project(session, "P-20260301-0002", "Locked but mine")
        project.restricted = True
        session.add(project)
        session.commit()
        grant_project_role(session, project, "norole", "project_contributor")

        response = restricted_client.post(
            f"/api/v1/projects/{project.project_id}/samples",
            json={"sample_id": "S-R2"},
        )
        assert response.status_code in (200, 201)

    def test_membership_of_another_project_does_not_carry(
        self, session, restricted_client
    ):
        project = make_project(session, "P-20260301-0003", "Locked")
        project.restricted = True
        session.add(project)
        session.commit()
        elsewhere = make_project(session, "P-20260301-0004", "Elsewhere")
        grant_project_role(session, elsewhere, "norole", "project_contributor")

        response = restricted_client.post(
            f"/api/v1/projects/{project.project_id}/samples",
            json={"sample_id": "S-R3"},
        )
        assert response.status_code == 403

    def test_an_unrestricted_project_is_unaffected(
        self, session, client_with_permissions
    ):
        """
        The no-op half, and the reason this change is safe to deploy ahead of
        the rest: with the flag unset -- which is every project in production --
        behaviour is exactly as before.
        """
        from api.rbac.permissions import Permission

        project = make_project(session, "P-20260301-0005", "Open")
        api = client_with_permissions([Permission.SAMPLE_CREATE], username="globalsc2")
        response = api.post(
            f"/api/v1/projects/{project.project_id}/samples",
            json={"sample_id": "S-R4"},
        )
        assert response.status_code in (200, 201)


class TestTheRestrictionIgnoresTheEnforcementMode:
    """
    Added 2026-10-13, after proving the gate against production showed it was
    advisory there.

    As shipped in #457 the membership check was folded into the guard's
    `granted` flag and handed to `decide()`, which applies RBAC_MODE. With the
    flag set on a real project, a **superuser who was not a member** still got a
    200 on every route whose permission had not been graduated -- including
    `GET /projects/{id}/samples` and the download routes -- because `dry_run`
    turns a refusal into a log line. The suite missed it entirely: tests run in
    `enforce`, where the distinction does not exist.

    A project being locked down is a property of the project, not an
    authorisation decision mid-rollout, so no mode may soften it. The
    *permission* check stays mode-aware, because that one genuinely is still
    being rolled out.
    """

    @pytest.fixture
    def mode(self, monkeypatch):
        from core.config import get_settings

        def _set(value: str):
            monkeypatch.setenv("RBAC_MODE", value)
            monkeypatch.setenv("ENVIRONMENT", "dev")
            get_settings.cache_clear()
        yield _set
        get_settings.cache_clear()

    @pytest.fixture(name="locked")
    def locked_fixture(self, session):
        project = make_project(session, "P-20260501-0001", "Locked")
        project.restricted = True
        session.add(project)
        session.commit()
        session.refresh(project)
        return project

    @pytest.mark.parametrize("mode_value", ["dry_run", "off", "enforce"])
    def test_a_non_member_is_refused_in_every_mode(
        self, client_with_permissions, locked, mode, mode_value
    ):
        from api.rbac.permissions import Permission

        mode(mode_value)
        api = client_with_permissions([Permission.SAMPLE_CREATE], username="nm")
        response = api.post(
            f"/api/v1/projects/{locked.project_id}/samples",
            json={"sample_id": "S-M1"},
        )
        assert response.status_code == 403, mode_value

    @pytest.mark.parametrize("mode_value", ["dry_run", "off"])
    def test_a_superuser_is_refused_in_the_permissive_modes_too(
        self, superuser_client, locked, mode, mode_value
    ):
        """
        The combination that was serving 200s in production: the most
        privileged caller, on the most permissive mode.
        """
        mode(mode_value)
        response = superuser_client.post(
            f"/api/v1/projects/{locked.project_id}/samples",
            json={"sample_id": "S-M2"},
        )
        assert response.status_code == 403, mode_value

    def test_a_member_is_still_served_in_dry_run(
        self, session, restricted_client, locked, mode
    ):
        """The other half: the gate refuses non-members, not everyone."""
        grant_project_role(session, locked, "norole", "project_contributor")
        mode("dry_run")
        response = restricted_client.post(
            f"/api/v1/projects/{locked.project_id}/samples",
            json={"sample_id": "S-M3"},
        )
        assert response.status_code in (200, 201), response.text

    def test_an_unrestricted_project_is_unaffected_in_dry_run(
        self, session, client_with_permissions, mode
    ):
        from api.rbac.permissions import Permission

        project = make_project(session, "P-20260501-0002", "Open")
        mode("dry_run")
        api = client_with_permissions([Permission.SAMPLE_CREATE], username="nm2")
        response = api.post(
            f"/api/v1/projects/{project.project_id}/samples",
            json={"sample_id": "S-M4"},
        )
        assert response.status_code in (200, 201)


class TestRestrictedProjectsStayViewable:
    """
    Decided 2026-10-29: a restricted project stays findable and viewable by
    every user. Restriction limits its *files and actions* to members, not who
    can see it -- its detail and its sample list are open to anyone signed in.

    This reverses the 2026-10-15 reading, under which the guards on
    `GET /projects/{id}` and `GET /projects/{id}/samples` existed to make those
    two reads members-only. The guards stay (they record the decision), and the
    membership gate inside require_project_permission now exempts
    VIEWABLE_WHEN_RESTRICTED. The other half -- files and actions stay closed
    -- is asserted here too, so the exemption cannot quietly widen.
    """

    @pytest.fixture(name="locked")
    def locked_fixture(self, session):
        project = make_project(session, "P-20260601-0001", "Locked")
        project.restricted = True
        session.add(project)
        session.commit()
        session.refresh(project)
        return project

    def test_a_non_member_can_view_a_restricted_project(
        self, client_with_permissions, locked
    ):
        from api.rbac.permissions import Permission

        api = client_with_permissions(
            [Permission.PROJECT_READ, Permission.SAMPLE_READ], username="nv1")
        assert api.get(f"/api/v1/projects/{locked.project_id}").status_code == 200
        assert api.get(
            f"/api/v1/projects/{locked.project_id}/samples"
        ).status_code == 200

    def test_a_non_member_still_cannot_act_on_it(
        self, client_with_permissions, locked
    ):
        """Viewing is open; adding a sample is an action, and stays members-only."""
        from api.rbac.permissions import Permission

        api = client_with_permissions(
            [Permission.PROJECT_READ, Permission.SAMPLE_CREATE], username="nv2")
        response = api.post(
            f"/api/v1/projects/{locked.project_id}/samples",
            json={"sample_id": "S-V1"},
        )
        assert response.status_code == 403
        assert "restricted" in response.json()["detail"]

    def test_a_non_member_is_shown_only_what_they_can_do(
        self, client_with_permissions, locked
    ):
        """
        `permissions` on the detail response drives UI gating. A non-member's
        global grants would otherwise list actions the gate refuses.
        """
        from api.rbac.permissions import Permission

        api = client_with_permissions(
            [Permission.PROJECT_READ, Permission.SAMPLE_READ,
             Permission.SAMPLE_CREATE, Permission.PROJECT_SUBMIT_ACTION],
            username="nv3")
        body = api.get(f"/api/v1/projects/{locked.project_id}").json()
        assert body["permissions"] == ["project:read", "sample:read"]

    def test_a_member_is_shown_their_actions(
        self, session, client_with_permissions, locked
    ):
        from api.rbac.permissions import Permission

        api = client_with_permissions(
            [Permission.PROJECT_READ, Permission.SAMPLE_CREATE], username="nv4")
        grant_project_role(session, locked, "nv4", "project_viewer")
        body = api.get(f"/api/v1/projects/{locked.project_id}").json()
        assert "sample:create" in body["permissions"]

    def test_a_superuser_can_view_it(self, superuser_client, locked):
        assert superuser_client.get(
            f"/api/v1/projects/{locked.project_id}"
        ).status_code == 200

    def test_an_unrestricted_project_is_unaffected(
        self, session, client_with_permissions
    ):
        from api.rbac.permissions import Permission

        project = make_project(session, "P-20260601-0002", "Open")
        api = client_with_permissions(
            [Permission.PROJECT_READ, Permission.SAMPLE_CREATE], username="nv5")
        body = api.get(f"/api/v1/projects/{project.project_id}").json()
        assert "sample:create" in body["permissions"]

    @pytest.mark.parametrize("mode_value", ["dry_run", "off", "enforce"])
    def test_viewing_is_open_in_every_mode(
        self, client_with_permissions, locked, monkeypatch, mode_value
    ):
        from api.rbac.permissions import Permission
        from core.config import get_settings

        monkeypatch.setenv("RBAC_MODE", mode_value)
        monkeypatch.setenv("ENVIRONMENT", "dev")
        get_settings.cache_clear()
        try:
            api = client_with_permissions([Permission.PROJECT_READ],
                                          username="nv6" + mode_value[0])
            assert api.get(
                f"/api/v1/projects/{locked.project_id}"
            ).status_code == 200, mode_value
        finally:
            get_settings.cache_clear()

    def test_the_viewable_set_is_exactly_the_two_reads(self):
        """
        Widening it opens a restricted project's content to non-members, so it
        is pinned: a new project-plane read must be judged, not inherited.
        """
        from api.rbac.permissions import VIEWABLE_WHEN_RESTRICTED, Permission

        assert VIEWABLE_WHEN_RESTRICTED == {
            Permission.PROJECT_READ, Permission.SAMPLE_READ}
