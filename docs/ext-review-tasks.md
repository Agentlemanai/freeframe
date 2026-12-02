# Review tasks, client / internal visibility, events (Garlomedia fork)

This is the fork's own feature, not upstream FreeFrame's. It is phase 1 of
Garlomedia's review-driven editing: a review comment becomes a **task**, the
task is done by a person or an agent, comes back as a **version**, and is
approved in FreeFrame. FreeFrame only holds the review side. Handing tasks to
machines, DaVinci Resolve and proxies belong to the gateway and Garlo Worker.

All of it lives in `apps/api/ext` and `apps/web/components/ext`. The upstream
files it touches are listed at the end, so a merge from upstream knows where to
look.

## Who sees what

| Tier | Who | Sees |
| --- | --- | --- |
| Manager | project **owner**, instance admin | everything; may publish a version, make a comment client-visible, approve, reject and cancel tasks |
| Team | project **editor** | everything internal; may create tasks and write notes; cannot show anything to the client |
| Client | project **reviewer** and **viewer**, a direct share, a public project's visitors, every share link, guests | only `public` comments and versions |

A comment or a version is `public` (the client may see it) or `internal`.
Tasks and their notes are always internal; a note has no visibility column, so
there is nothing that could make one client-visible.

Defaults:

- A client's comment is `public`.
- A manager's comment is `internal` unless they choose `public`.
- An editor's comment is always `internal`. A request for `public` is stored as
  `internal`, not refused.
- A reply under an internal comment is `internal`, whoever writes it.
- A version uploaded by an editor or by the gateway is `internal` until a
  manager presses **Publish to client**. A manager's own upload is `public`,
  as it was before.
- A share link shows the client's view to everyone, the owner included.

### How it is enforced

Not per endpoint. Every request's database session carries a *viewer*, and one
SQLAlchemy `do_orm_execute` listener (`ext/visibility.py`) adds the visibility
condition to every ORM `SELECT` on `comments` and `asset_versions`. An endpoint
that forgets to filter still cannot return an internal row to a client. A
request session starts as "public only" (`database.get_db`), signing in binds
the user (`middleware/auth.py`), and a share link puts it back to "public only"
(`permissions.validate_share_link`). Celery tasks and scripts are not filtered.

Live events about internal rows go on a second Redis channel,
`project:<id>:internal`, which only the team's streams subscribe to.

`apps/api/tests/test_ext_visibility.py` reads every client-reachable endpoint
as a reviewer, a viewer, a public-project visitor and through a share link, and
fails if anything internal appears. Switching the listener off makes 64 of
those tests fail.

## Tasks

```
open → claimed → in_progress → proposed → approved
                                  └─ rejected: back to open, with the manager's note
open / claimed / in_progress / proposed ⇄ needs_info   (a question, with a note)
anything not finished → cancelled                       (a manager)
```

- The **gateway** may set `claimed`, `in_progress`, `proposed`, `needs_info`,
  and back to `open` when a lease runs out.
- Only a **manager** approves, rejects or cancels.
- An **agent** can be assigned at the `radio`, `rough` and `review` stages only.
  `selects`, `fine`, `finish` and `deliver` are for people.
- Nothing is assigned on a version a manager has approved.
- A task under way cannot be reassigned; the gateway returns it to `open` first.

Kinds: `cut_trim`, `b_roll`, `music`, `sfx`, `caption_title`, `mograph`,
`audio`, `colour`, `question`, `global`. Frames are on the version the task was
created on; equal in and out is a point, both empty is the whole video.

## API

Served under `/api/ext` in production. Full schemas are in FastAPI's `/docs`
under "ext: review tasks". "Team" means owner, editor or admin on the project.

| Method and path | Who | What |
| --- | --- | --- |
| `GET /ext/assets/{id}/context` | anyone with access | what the caller may do on this asset |
| `POST /ext/tasks` | team | create, from a comment (`source_comment_id`) or new |
| `GET /ext/tasks` | team, gateway | filters: `project_id`, `asset_id`, `version_id`, `status` (comma-separated), `stage`, `assignee_type`, `assignee_person_id` |
| `GET /ext/tasks/{id}` | team, gateway | |
| `GET /ext/tasks/{id}/context` | team, gateway | the task with its project, video, version (fps, Resolve timeline), source comment and notes |
| `GET /ext/people?ids=&emails=` | gateway, admin | match FreeFrame accounts with the gateway's people; nothing is listed without a key |
| `GET /ext/posters?asset_ids=` | gateway, admin | one presigned link (good for an hour) to the poster image of each asset's newest version that has one, internal versions included; at most 100 ids; an asset without a poster is left out |
| `PUT /ext/projects/{id}/members` | gateway (`members:write`) | `{email, name?, role: editor\|reviewer\|viewer}`: put a person on the project; makes a waiting account if there is none (their first sign-in opens it); never changes an owner; sends no email |
| `DELETE /ext/projects/{id}/members?email=` | gateway (`members:write`) | take a person off the project; an owner is refused (409) |
| `PATCH /ext/tasks/{id}` | team | instruction, kind, stage, frames, assignee |
| `POST /ext/tasks/{id}/status` | gateway, manager | move a task; `result_version_id` is required for `proposed`, a `note` for `needs_info` |
| `POST /ext/tasks/{id}/approve` | manager | |
| `POST /ext/tasks/{id}/reject` | manager | needs a `note` |
| `GET` / `POST /ext/tasks/{id}/notes` | team, gateway | the internal thread |
| `GET /ext/versions/{id}/meta` | team, gateway | |
| `PUT /ext/versions/{id}/meta` | gateway | Resolve project and timeline, start timecode, fps, author, tasks resolved |
| `POST /ext/versions/{id}/publish` | manager | publish to client; `409 fix_check_incomplete` while earlier comments are unchecked, unless `?force=true` |
| `GET /ext/assets/{id}/comments?version_id=&include_resolved=` | team, gateway | a version's comments with frames (`frame_in`/`frame_out` at the version's fps), replies, drawing flag, and the version's Resolve project, timeline, start timecode and fps; newest ready version when left out; resolved left out unless asked |
| `GET /ext/assets/{id}/comments/export?format=` | team, gateway | upstream's marker files (`edl` for Resolve, `premiere_xml`, `fcpxml`, `csv`), with the version's Resolve start timecode in the EDL |
| `GET /ext/versions/{id}/fix-checks` | team, gateway | the earlier comments to check on this version, with what was found |
| `PUT /ext/versions/{id}/fix-checks/{comment_id}` | team | `{status: fixed\|not_fixed\|wont_fix\|null, note?}`; closed once the version is published |
| `PATCH /ext/comments/{id}/visibility` | manager | `public` or `internal`; hiding a comment hides its replies |
| `GET /ext/events?since=&limit=` | gateway, admin | catch-up |
| `POST /ext/assets/{id}/versions` | gateway | start an internal version, returns one presigned PUT URL |
| `POST /ext/versions/{id}/finalize` | gateway | the file is in storage: start the transcode |
| `POST` / `GET` / `DELETE /ext/gateway-tokens` | admin | create (shown once), list, revoke |

A client asking for a task, a note or version metadata is answered `404`, as if
it did not exist.

## The gateway account

An instance admin creates a token (`POST /ext/gateway-tokens`); it starts with
`ffgw_`, is shown once, and only its SHA-256 is stored. The gateway sends it as
`Authorization: Bearer ffgw_…`. It works on `/ext` only.

Scopes: `read`, `versions:write`, `notes:write`, `tasks:status`. No scope lets
the gateway approve, reject, cancel, publish, change a comment's visibility,
create or edit a task, or manage tokens; those routes refuse a gateway token.

Upload: `POST /ext/assets/{id}/versions` with the file's name, type and size,
the `author_person_id` (an owner or editor of the project: the editor, or the
person an agent worked for) and the Resolve metadata. `PUT` the file to the
returned `upload_url` with the same `Content-Type`, then call `finalize`. One
PUT per file, so at most 5 GiB. Storage keys never leave the server.

## Events

Every change writes one row to `ext_events` in the same database transaction,
so there is an event exactly when the change committed. `seq` rises in commit
order.

| Type | When |
| --- | --- |
| `task.created`, `task.updated`, `task.status_changed` | `status_changed` carries `from`, `to`, `by` and `rejected` |
| `task_note.created` | |
| `comment.created`, `comment.visibility_changed` | |
| `version.created` | an upload was completed, by a person or the gateway |
| `version.published` | carries `resolved_comment_ids` and `unchecked_comments` |
| `fix_check.updated` | an earlier comment checked (or cleared) on a version |

**Webhook.** Set `EXT_GATEWAY_WEBHOOK_URL` and `EXT_GATEWAY_WEBHOOK_SECRET`.
Each event is one `POST` with the JSON body
`{"seq", "type", "project_id", "payload", "created_at"}` and the headers
`X-FreeFrame-Signature: sha256=<HMAC-SHA256 of the body with the secret>`,
`X-FreeFrame-Event` and `X-FreeFrame-Seq`. Events are sent in `seq` order; the
next is not sent until the gateway answers 2xx. A failure is retried after 5 s,
doubling to 15 minutes, and given up on after 12 attempts (it stays readable
through the catch-up endpoint). The receiver should verify the signature on the
raw body and ignore a `seq` it has already processed.

**Catch-up.** `GET /ext/events?since=<last seq seen>` returns what came after,
in order, with `last_seq` to pass next time.

Delivery runs on the `email_high` Celery queue, so no new worker is needed, and
from the beat schedule every minute as the safety net.

## Every comment is a task

A new top-level comment, the client's or the team's, becomes an open task in the
same transaction: kind `comment`, stage `review`, the project's editors' pool
(`role_pool` / `editor`), the comment's text as the instruction, its timecode in
frames. Replies never do; nor does a comment on a version a manager approved.
Comments from before this change keep the "Make task" button.

- Editing the comment edits the task while its instruction is still the old text.
- Deleting the comment cancels the task if nobody has started on it.
- **Not a task** (`POST /ext/tasks/{id}/dismiss`, team): cancels an open task made
  from a comment, with that note; the comment stays.
- Publishing a version approves the tasks whose comments the fix check found fixed
  (result: the published version) and cancels the won't-fix ones.

## Fix check

Before a new version goes to the client, the team goes through the comments
made on earlier versions and marks each **fixed**, **not fixed** or **won't
fix**, comparing the two versions side by side. Internal only.

- **On the list:** top-level comments (client and internal) on earlier versions
  of the asset, not deleted, not resolved, and not already found fixed or won't
  fix on an earlier version. A comment found not fixed comes back on the next
  version, marked "not fixed in vN".
- **On screen:** beside the version switcher, "Fixes 3/7" opens the compare
  view (`?compare=<previous>&right=<this>&check=1`) with the checklist in its
  left column. A row jumps both players to the comment and shows its drawing;
  "Comments" switches back to the normal comment list.
- **Publishing waits for it.** With unchecked comments the dialog says how many
  and offers "Check fixes" or "Publish anyway" (`?force=true`).
- **On publish,** comments found fixed on this version or an earlier unpublished
  one are resolved, so the client sees them done together with the new version.
  An internal comment marked won't fix is resolved too; a client's comment
  marked won't fix stays open, for a reply.
- **Who:** the team (owner, editor, admin) checks; the gateway can read the list
  but not decide; a client gets 404.

Table `ext_fix_checks` (one row per version and comment; no row = not checked),
migration `e3f9c1d5a7b2_ext_fix_checks.py`.

## Hidden videos and bulk tools

A whole **video** (an asset, with every version and comment on it) can be
hidden from the client too: `assets.visibility`, `public` or `internal`. A
folder has no setting of its own. The client tier does not see a folder whose
videos, its subfolders' included, are all hidden; an empty folder stays
visible, as upstream. Hidden wins over every share link: a link that includes a
hidden video, its folder or the whole project simply does not show it, and
shows it again once it is shown.

The same listener enforces it: a client's query on `assets` leaves out hidden
ones, a query on `folders` leaves out folders with only hidden videos, and the
comments and versions of a hidden video are filtered as if they were internal.
Notifications (comments, mentions, assignment), share-link activity and live
events about a hidden video stay with the team.

New videos start like their first version: an editor's upload is hidden, an
owner's is visible. Existing videos stay visible.

Bulk tools (`apps/api/ext/bulk.py`). A selection is asset ids and folder ids
of one project, or `whole_project`; a folder stands for every live video below it.

| Route | Who | Does |
| --- | --- | --- |
| `POST /ext/projects/{id}/bulk/resolve` | team | what a selection stands for: totals, hidden, unpublished newest versions |
| `POST /ext/projects/{id}/bulk/visibility` | hide: team; show: manager | hide or show every video in the selection; `asset.visibility_changed` event |
| `POST /ext/projects/{id}/bulk/publish-latest` | manager | publish each video's newest version (`show_assets` also shows hidden videos; `force` skips the fix check); lists what it skipped |
| `GET /ext/projects/{id}/folder-visibility` | team | per folder: videos below it and how many are hidden (folder badges) |
| `POST /ext/share-links/{id}/items` | team | add folders and videos to an existing link; what it already shows is skipped |
| `POST /ext/projects/{id}/share-links/bulk` | team | turn links on or off, access, downloads, versions, expiry, or delete them |
| `GET /ext/projects/{id}/share-links/hidden` | team | per link: hidden videos it would show |
| `POST /ext/projects/{id}/bulk/direct-share` (`/remove`) | team | give one person or team direct access to the selection, one email for the lot; or take it away |

In the web app (`components/ext/bulk-visibility.tsx`): an eye-off mark on hidden
videos and "3 of 12 hidden" on folders; in the selection bar **Select** (only
hidden / only visible / invert), **Hide**, **Show**, **Publish latest**, **Add
to link**, **Share with…**; and a toolbar menu with a hidden / visible filter,
the same actions for the open folder or the whole project, and **Manage share
links…** for bulk link changes. `apps/api/tests/test_ext_hidden_assets.py`
reads every client-reachable listing and share route as a client and checks
that nothing hidden appears; switching the new conditions off makes 72 of its 100 tests fail.

Not live yet: a client's open project page does not drop a video hidden while it
is open until it reloads (the server already sends `assets_visibility_changed`).

## Walk-through

`apps/api/scripts/ext_demo.py` walks comment → task → proposed version →
approve → publish against a running instance, as the owner and as the gateway.

## Upstream files this touches

Each edit is a call into `apps/api/ext` or `components/ext`, marked `Fork` in
the source.

| File | Why |
| --- | --- |
| `apps/api/database.py` | a request session starts as a public-only viewer |
| `apps/api/middleware/auth.py` | signing in binds the user as the session's viewer |
| `apps/api/services/permissions.py` | a share link puts the session back to public-only |
| `apps/api/models/asset.py`, `schemas/asset.py` | `asset_versions.visibility` |
| `apps/api/models/__init__.py` | registers the ext tables |
| `apps/api/schemas/comment.py` | `visibility` left out means "by role", not "public" |
| `apps/api/routers/comments.py` | visibility by role; no notification or mention to a client about an internal comment; `comment.created` events; internal live channel |
| `apps/api/routers/upload.py`, `routers/assets.py` | visibility of a new version; `version.created` event |
| `apps/api/routers/notifications.py` | a notification whose comment the caller cannot read is not listed |
| `apps/api/services/versions.py` | the next version number counts internal versions for every caller |
| `apps/api/services/event_service.py`, `routers/events.py` | the team's streams also listen on the internal channel |
| `apps/api/services/verdicts.py`, `tasks/transcode_tasks.py` | events about an internal version go on the internal channel |
| `apps/api/tasks/celery_app.py` | registers, routes and schedules webhook delivery |
| `apps/api/config.py`, `.env.example` | the two webhook settings |
| `apps/api/main.py` | mounts the `/ext` router |
| `apps/api/tests/test_cleanup_soft_deleted.py` | lists the ext foreign keys, which delete by `ON DELETE` rules |
| `apps/api/tests/test_share_comment_scope.py`, `test_share_comment_replies.py`, `test_superadmin_access.py` | one test each adjusted to the tiers above |
| `apps/web/types/index.ts` | `AssetVersion.visibility` |
| `apps/web/hooks/use-sse.ts` | three ext event types |
| `apps/web/components/review/comment-input.tsx` | default visibility by role; an editor has no toggle |
| `apps/web/components/review/comment-panel.tsx` | mounts the comment actions |
| `apps/web/components/review/version-switcher.tsx` | lock on an internal version |
| `apps/web/app/(dashboard)/projects/[id]/assets/[assetId]/page.tsx` | mounts the provider, the task panel, the dialog and Publish to client; closing compare also drops `check` |
| `apps/api/routers/comments.py` (create, reply, share comment, edit, delete) | a comment's event and its task come from `ext/comment_tasks.py`; edits and deletes reach the task |
| `apps/web/hooks/use-sse.ts` | a new comment also reaches the extension (its task) |
| `apps/api/routers/comments.py` | the comment export is split into the route (access) and `build_comment_export` (the file), which the gateway's read path reuses |
| `apps/web/components/review/compare/compare-overlay.tsx` | with `?check=1` the left column holds the fix check, and starts open; the right panel switches between both versions' comments (`components/ext/compare-comment-tabs.tsx`) |
| `apps/api/models/asset.py`, `schemas/asset.py` | `assets.visibility` |
| `apps/api/routers/upload.py` | a new video starts hidden or shown as its first version |
| `apps/api/routers/assets.py` | no assignment notification about a hidden video to a client |
| `apps/api/routers/share.py` | share-link activity about a hidden video is not listed to a client |
| `apps/web/components/projects/asset-grid.tsx`, `asset-card.tsx`, `folder-card.tsx` | slots for the hidden mark, the folder note and the selection bar's extra actions |
| `apps/web/app/(dashboard)/projects/[id]/page.tsx` | mounts the bulk visibility tools and the filter |
| `apps/web/types/index.ts` | `Asset.visibility` |

Migration: `apps/api/alembic/versions/e1x7a2b3c4d5_ext_review_tasks_phase1.py`.
Existing versions become `public`. Existing comments keep their visibility,
and a reply stored `public` under an internal comment becomes `internal`.

Migration `e4h2c6d8f0a1_ext_asset_visibility.py` adds `assets.visibility`;
every existing video stays `public`.
