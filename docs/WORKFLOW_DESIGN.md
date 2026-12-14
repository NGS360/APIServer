# Workflow Design

Status: **implemented on branch `workflow-design-v2`**. Not yet committed, migrated in production, or deployed. Open items are listed at the end.

## Goal

A reference workflow is maintained (and versioned) in one (reference) project and copied into working projects.
A reference workflow can be updated to newer versions.
A workflow id should point to the reference workflow, independent of version.
A version slug should be appended to the workflow id to get a specific version, no slug refers to the latest version.

Working projects run a fixed version of a workflow.
A user can copy a reference workflow into a working project resulting in a working project copy of the reference workflow.
The working project copy will contain an id pointing to the source workflow.
If the reference workflow is upgraded, a user can choose to upgrade the working project copy or keep the existing copy without upgrade.
A working project copy can be upgraded from the reference workflow any number of times while it stays linked to it.
A working project copy can be disconnected from the reference workflow. A disconnected copy is independent: it keeps its versions and id, and it can no longer be upgraded from the reference.

## Use case

Version numbers start at 1.

1. Create workflow `R` in a reference project. `R` is the **reference workflow id**. `R` has version 1.
2. Copy `R` into a working project. The copy `P` is the **working project workflow id**. `P` has version 1, with the same number as `R`'s.
3. Submit runs against `P` for a set of samples. Unpinned runs use `P`'s latest version, which is 1.
4. Add version 2 to `R`. `R` keeps its id.
5. `P` is still on version 1. Unpinned runs against `P` still use version 1.
6. Update `P`. It gets version 2 and `P` keeps its id and its link to `R`. Runs from before the update stay on version 1, and `P/1` still runs version 1.
7. Repeat step 4 and step 6 as often as needed, while `P` stays linked.

## Entities

`ProjectWorkflow` and `WorkflowVersion` are separate tables. Workflow-level state (name, source link, disconnect) lives in one row, and each version is a separate row that refers to it.

### `ProjectWorkflow` (table `projectworkflow`)

One row per workflow, whether it is a reference or a project copy.

| Field | Notes |
| --- | --- |
| `id` | UUID. Stable for the life of the workflow. |
| `project_id` | Owning project (FK to `project.project_id`). |
| `name` | Unique within `project_id`. |
| `description` | Optional free text. Null when not given. |
| `source_workflow_id` | Null for a reference. For a copy, the reference it came from. Cleared only by an explicit disconnect, which makes the copy independent. |
| `created_at`, `created_by` | |

Constraint: unique `(project_id, name)`.

A workflow has no pointer to a current version. Its latest version is the highest version number it holds.

Workflow-level attributes are key/value pairs in `ProjectWorkflowAttribute` (table `projectworkflowattribute`). They apply to every version of the workflow.

Constraint: unique `(projectworkflow_id, key)`, case-insensitive as today.

### `WorkflowVersion` (table `workflowversion`)

One row per immutable version.

| Field | Notes |
| --- | --- |
| `id` | UUID. The NGS360 id of this version row. Each run records it. |
| `workflow_id` | Owning workflow. |
| `version` | Integer, starting at 1. A copy keeps the source's number. |
| `body`, `compression`, `content_hash` | Compressed definition (gzip), and a SHA-256 of the uncompressed text. |
| `definition_uri` | Source reference only. |
| `inputs`, `outputs` | JSON. |
| `source_version_id` | For a copy, the version it was copied from. Null for a reference's own versions. |
| `external_engine_workflow_id` | The execution engine's id for this version. Set when the version is registered. |
| `created_at`, `created_by` | |

Constraint: unique `(workflow_id, version)`.

### `WorkflowVersionAttribute` (table `workflowversionattribute`)

Key/value attributes on a version. The Lambda tags come from these.

Constraint: unique `(workflow_version_id, key)`.

## Addressing

- `GET /workflows/{workflow_id}` returns the workflow and all its versions.
- `GET /workflows/{workflow_id}/{version}` returns that version exactly.
- `GET /workflows/versions/{version_id}` returns one version by its id, including its engine id. The GA4GH WES service uses this.
- A bare `{workflow_id}` does not yet resolve to its latest version through any route. A `resolve_version` helper exists in the service layer, but no route or caller uses it yet.

Every run records the version row id it ran, so later changes never affect it.

## Operations

| Operation | Effect |
| --- | --- |
| **Create** a reference | Creates `ProjectWorkflow` `R`, with its optional description and workflow attributes, and version 1. |
| **Add a version** to a reference | Creates the next version of `R` (max + 1). That becomes `R`'s latest. `R.id` is unchanged. Returns 201. |
| **Copy** into a project | Looks for a workflow in the target project with the same name as `R`, and decides by its source: (1) if it is linked to `R` (`source_workflow_id = R`), return it unchanged; no new workflow is created, and the response is 200. (2) If no workflow has that name, create `P` with `source_workflow_id = R` and copy every version of `R`, in order, with the same version numbers. Each copied version has `source_version_id` set to its source. The copy is all or nothing, and the response is 201. The copy also takes the source's description and workflow attributes. (3) If a workflow with that name exists but is not linked to `R` (another reference, a disconnected copy, or one created by hand), return 409. Nothing is copied or changed. |
| **Update** a project workflow | Requires `P.source_workflow_id` to be set. Copies each version of `P`'s source whose number is above `P`'s latest, in order. `P.id` and the link are unchanged. Can be repeated any number of times. If `P` is already at the source's latest, it's a no-op. |
| **Disconnect** a project workflow | Sets `P.source_workflow_id` to null. `P` keeps all its versions and its id, but can no longer be updated from the reference. This is explicit and separate from update. |
| **Submit** a run | The caller sends a version id: the NGS360 id of one version row. The caller never resolves versions. PAML gets this id from the working copy's latest version when it copies or looks up the workflow. The GA4GH WES service looks the id up in NGS360 (`GET /workflows/versions/{version_id}`), gets the version's engine id, and runs exactly that version. The run records the version row id. |
| **Read** a workflow | Returns the workflow, its description and attributes, and its version list (metadata only). |
| **Read** a version | Returns one version. |

Versions are never edited or deleted. A new definition is always a new version.

An update only moves forward. It can't make a copy's latest older than the versions it already holds. To run an older version, pin it with `P/{version}`.

## Engine registration

Every version is registered with the execution engine when it enters a workflow, whether it comes from a reference version, a copy, or an update:

- The first version of a workflow is registered as a new engine workflow (`create_workflow`).
- Later versions are registered as a new version of the first version's engine workflow (`create_workflow_version`).

A copy of a workflow with `n` versions registers `n` engine versions. The copy registers them in version order.

Registration happens before the database commit. If the engine call fails, the request rolls back and returns 502. An engine workflow that was already created cannot be deleted from NGS360, so a failure after a first registration can leave an orphaned engine workflow.

### Lambda payload

`post_workflow_to_lambda` sends:

| Key | Value |
| --- | --- |
| `source` | `ngs360` |
| `action` | `create_workflow` for a first version, with `name`; `create_workflow_version` for later versions, with `external_workflow_id` set to the first version's engine id |
| `id` | The workflow's id (`ProjectWorkflow.id`) |
| `workflow_version_id` | The version row's id (`WorkflowVersion.id`) |
| `version_number` | The version number |
| `tags` | The version's attributes, plus `ngs360_env` and `ngs360_project_id` |
| `body` | The decompressed definition text |
| `content_hash` | SHA-256 of the definition |

The Lambda owner has not yet confirmed this contract.

## Engine requirements

The design assumes the execution engine provides the following. These are not yet verified.

- **Pinning.** Submitting an engine id runs exactly that version. Registering a later version
  must not change what an earlier id runs.
- **Immutability.** A registered version cannot be changed.
- **Adding versions.** A new version of an existing engine workflow can be registered, and
  it gets its own engine id.
- **Independence of copies.** A project copy is registered on its own. The engine does not
  need to know which reference it was copied from.

If the engine can't meet a requirement, the design changes. For example, if registering a
new version can't reuse the first version's workflow, every version becomes its own engine
workflow.

## API

```text
POST   /projects/{project_id}/workflows                           create a reference (version 1)
POST   /projects/{project_id}/workflows/{workflow_id}/versions    add a version (becomes latest)
POST   /projects/{project_id}/workflows/copy                      copy every version into this project (200 reuse, 201 created)
POST   /projects/{project_id}/workflows/{workflow_id}/update      bring a linked copy up to the source's latest
POST   /projects/{project_id}/workflows/{workflow_id}/disconnect  clear the link; the copy becomes independent
GET    /projects/{project_id}/workflows                           list
GET    /workflows/{workflow_id}                                   one workflow, with its versions
GET    /workflows/{workflow_id}/{version}                         one version
GET    /workflows/versions/{version_id}                           one version by its id, with its engine id (WORKFLOW_READ)
```

Copy body: `{ "source_workflow_id": ..., "name": optional }`. Unknown fields are rejected with 422.

Create body: `name`, optional `description`, optional `attributes` (workflow-level), and the version fields (`body` or `definition_uri`, `version_attributes`, `inputs`, `outputs`). Unknown fields are rejected with 422.

Access:

- Project routes require `WORKFLOW_CREATE` on the project. Copy and update also require `PROJECT_READ` on the source project.
- The `/workflows` read routes require `WORKFLOW_READ`.
- The WES service authenticates with a service-account API key. That key resolves to a user, so the user needs a role that grants `WORKFLOW_READ`.
- Every reader of a version can see its engine id.

## Decisions

1. **Who resolves the submitted id?** Decided: the caller never resolves a version. The caller submits a version-specific id, which is the id of the working copy's latest version at the time it looks the workflow up. NGS360 maps that version id to the engine id. This matches SevenBridges, where a task runs the app id it is given, including its revision. Because the id names one version, a run that reuses an earlier task can only match that same version.
2. **Workflow-level attributes.** Decided: kept, as `ProjectWorkflowAttribute`, with an optional description. They apply to every version and are copied to a copy. The Lambda still reads version attributes only (see open items).
3. **Two copies of the same reference in one project.** Decided: not allowed. The copy rule returns the existing linked copy instead of making a second one. A disconnected copy keeps its name, so copying the same reference again returns 409 until that copy is renamed or removed. Renaming and removal are not yet designed.
4. **Launcher name reuse (PAML).** Decided: the launcher looks up the workflow by name in the project first, and uses any workflow it finds, whatever its source. It copies only when the name is free. The copy endpoint still returns 409 for an explicit copy onto a clashing name.

## Disconnection from the reference

A linked copy can be upgraded from the reference any number of times. Upgrading does not disconnect it, so the link stays through every update.

Disconnection is a separate, explicit action (`disconnect`). Once disconnected, the copy keeps its versions and id, and `update` is refused because there is no source. Lineage is kept on each version through `source_version_id`.

The goal was reworded to match: upgrading keeps the link, and disconnecting is a separate step.

## Open verification

These need testing against the execution engine before the design is final:

- Pinning: does an engine id always run the version it was registered for, even after a newer version exists?
- Immutability: can a registered version be changed?
- Adding versions: can a new version be registered against an existing engine workflow, and what id does it get?

## Open items

- **Migration.** `fa9f8fa3a57e` (revises `e7d2a4c9b1f0`) creates the three tables. It has not been run against production. Confirm production is at or after `e7d2a4c9b1f0` before deploying.
- **Lambda owner.** The payload contract above needs confirmation.
- **WES service.** It must call `GET /workflows/versions/{version_id}` and run the returned engine id.
- **MCP `ngs360` tools.** The `alias` parameter and the alias tools still need updating or removing.
- **PAML.** `copy_workflow` and `submit_task` are changed on `bugfix/ngs360_submit_task`. Not yet committed.
- **Workflow attributes and the engine.** The push script sends `owner: NGS360` as a workflow attribute. The Lambda reads version attributes only, so this does not reach the engine as a tag. Decide whether workflow attributes should be merged into the tags.
- **Renaming and removing workflows** are not designed.
- **Orphaned engine workflows** from a failed registration cannot be deleted from NGS360.

## Changelog

- Draft 1: initial design.
- Draft 2: added platform findings, renamed the engine id field to `engine_workflow_id`, and added open verification items.
- Draft 3: removed client-specific and platform-specific references. Added engine requirements.
- Draft 4: a copy now carries the source's full version history, with the same version numbers. Removed `current_version_id`: the latest version is the highest number, and an update only moves forward. Added the conflict with the goal.
- Draft 5: resolved the goal conflict. An update that copies versions sets `source_workflow_id` to null. Noted that a second upgrade needs a decision.
- Draft 6: a linked copy can be updated any number of times. Update no longer clears the link. Added an explicit `disconnect` operation and route. Reworded the goal's disconnection sentence to match.
- Draft 7: copy now decides by the existing workflow's source. A same-named workflow linked to the same reference is returned unchanged. A same-named workflow with any other source returns 409.
- Draft 8: version numbers start at 1 instead of 0.
- Draft 9: decided who resolves the submitted id, with an optional version argument.
- Draft 10: the caller never resolves versions. The submitted id is the version-specific id of the working copy's latest version at lookup time, and NGS360 maps it to the engine id.
- Draft 11: the GA4GH WES service looks up the submitted version id in NGS360 to get its engine id.
- Draft 12: `GET /workflows/versions/{version_id}` requires `WORKFLOW_READ`. The engine id is visible to every reader of a version.
- Draft 13: a copy request returns 201 when it creates the copy, and 200 when it returns the project's existing linked copy.
- Draft 14: the launcher (PAML) looks up the workflow by name first and uses any workflow it finds, whatever its source. It copies only when the name is free.
- Draft 15: matched the design to the implementation. Table and field names now follow the code (`ProjectWorkflow`, `WorkflowVersion`, `WorkflowVersionAttribute`, `external_engine_workflow_id`). The lookup path is `/workflows/versions/{version_id}`. Documented the migration, the Lambda payload, engine registration failure behaviour, and access rules. Workflow-level attributes and the one-copy rule are marked decided. Migrations are no longer out of scope.
- Draft 16: a workflow now has an optional description and workflow-level attributes (`ProjectWorkflowAttribute`). They are set on create, returned with the workflow, and copied to a copy. This reverses the Draft 15 decision to drop workflow-level attributes. The migration `fa9f8fa3a57e` was edited in place (not released): it adds `projectworkflow.description` and the `projectworkflowattribute` table.
