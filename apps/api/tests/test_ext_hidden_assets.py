"""Hidden videos and folders, and the bulk tools that switch them (ext/bulk.py).

Visibility lives on the asset. A hidden asset is gone for the client tier with
every version and comment on it, wherever they look: the project, its folders,
search, share links of every kind, notifications and live events. A folder has
no switch: the client tier does not see a folder whose videos are all hidden.

As in test_ext_visibility.py, every read is checked for *absence* as a client
and for *presence* as the team, so a test that finds nothing proves something.
"""
import uuid
from types import SimpleNamespace

import pytest

from apps.api.tests.ext_fixtures import http  # noqa: F401 - fixture

HIDDEN_NAME = "RAW-take-do-not-show-the-client"
HIDDEN_SUB_NAME = "RAW-sub-take-do-not-show-the-client"
MIXED_HIDDEN_NAME = "MIXED-hidden-do-not-show-the-client"
HIDDEN_FOLDER = "RAW-FOLDER-do-not-show-the-client"
HIDDEN_SUBFOLDER = "RAW-SUBFOLDER-do-not-show-the-client"
HIDDEN_COMMENT = "comment on a hidden video, do not show the client"


@pytest.fixture
def studio(seed, live_db):
    """A project with an owner, an editor, a reviewer and a viewer:

        hero (visible, root)
        Raw/              every video hidden    → hidden from clients
            raw-take (hidden)
            Sub/          every video hidden    → hidden from clients
                sub-take (hidden)
        Mixed/            one of each           → visible
            mixed-shown, mixed-hidden
        Empty/            nothing               → visible, as upstream

    plus share links of every kind, and a public client comment on the hidden
    take made before it was hidden."""
    from apps.api.models.comment import Comment
    from apps.api.models.project import ProjectRole
    from apps.api.models.share import ShareLink, ShareLinkItem, SharePermission

    owner = seed.user(name="Olga Owner")
    editor = seed.user(name="Eddie Editor")
    reviewer = seed.user(name="Rita Client")
    viewer = seed.user(name="Viktor Client")
    project = seed.project(owner, name="Campaign film")
    seed.member(project, editor, ProjectRole.editor)
    seed.member(project, reviewer, ProjectRole.reviewer)
    seed.member(project, viewer, ProjectRole.viewer)

    raw = seed.folder(project, owner, name=HIDDEN_FOLDER)
    sub = seed.folder(project, owner, name=HIDDEN_SUBFOLDER, parent=raw)
    mixed = seed.folder(project, owner, name="Mixed")
    empty = seed.folder(project, owner, name="Empty")

    def asset(name, folder=None, hidden=False):
        a = seed.asset(project, owner, name=name, folder=folder)
        seed.version(a, owner, number=1, s3_keys=True)
        a.visibility = "internal" if hidden else "public"
        return a

    hero = asset("hero")
    raw_take = asset(HIDDEN_NAME, raw, hidden=True)
    sub_take = asset(HIDDEN_SUB_NAME, sub, hidden=True)
    mixed_shown = asset("mixed-shown", mixed)
    mixed_hidden = asset(MIXED_HIDDEN_NAME, mixed, hidden=True)
    live_db.flush()

    from apps.api.models.asset import AssetVersion
    raw_v1 = live_db.query(AssetVersion).filter(AssetVersion.asset_id == raw_take.id).one()
    c_hidden = Comment(asset_id=raw_take.id, version_id=raw_v1.id, author_id=reviewer.id,
                       body=HIDDEN_COMMENT, visibility="public")
    live_db.add(c_hidden)
    live_db.flush()
    from apps.api.models.activity import Notification, NotificationType
    from apps.api.models.share import ShareLinkActivity, ShareActivityAction
    for user in (reviewer, viewer):
        live_db.add(Notification(user_id=user.id, type=NotificationType.comment,
                                 asset_id=raw_take.id, comment_id=c_hidden.id))

    def link(**target):
        l = ShareLink(token=f"tok-{uuid.uuid4().hex}", created_by=owner.id,
                      permission=SharePermission.comment, is_enabled=True, **target)
        live_db.add(l)
        live_db.flush()
        return l

    project_link = link(project_id=project.id)
    live_db.add(ShareLinkActivity(share_link_id=project_link.id, action=ShareActivityAction.opened,
                                  actor_email="guest@example.com", asset_id=raw_take.id, asset_name=HIDDEN_NAME))
    raw_link = link(folder_id=raw.id)
    hidden_asset_link = link(asset_id=raw_take.id)
    multi_link = link(project_id=project.id)
    live_db.add_all([
        ShareLinkItem(share_link_id=multi_link.id, asset_id=hero.id),
        ShareLinkItem(share_link_id=multi_link.id, asset_id=mixed_hidden.id),
    ])
    live_db.flush()

    secrets = [
        HIDDEN_NAME, HIDDEN_SUB_NAME, MIXED_HIDDEN_NAME, HIDDEN_FOLDER, HIDDEN_SUBFOLDER, HIDDEN_COMMENT,
        str(raw_take.id), str(sub_take.id), str(mixed_hidden.id), str(raw.id), str(sub.id), str(raw_v1.id),
    ]
    return SimpleNamespace(
        owner=owner, editor=editor, reviewer=reviewer, viewer=viewer, project=project,
        raw=raw, sub=sub, mixed=mixed, empty=empty,
        hero=hero, raw_take=raw_take, sub_take=sub_take, mixed_shown=mixed_shown, mixed_hidden=mixed_hidden,
        raw_v1=raw_v1, c_hidden=c_hidden,
        project_link=project_link, raw_link=raw_link, hidden_asset_link=hidden_asset_link, multi_link=multi_link,
        secrets=secrets,
    )


def _leaks(response, s):
    return [x for x in s.secrets if x in response.text]


def _fmt(template, s):
    return template.format(
        project=s.project.id, raw=s.raw.id, sub=s.sub.id, mixed=s.mixed.id, hero=s.hero.id,
        hidden=s.raw_take.id, hidden_v1=s.raw_v1.id, c_hidden=s.c_hidden.id,
        project_token=s.project_link.token, raw_token=s.raw_link.token,
        hidden_token=s.hidden_asset_link.token, multi_token=s.multi_link.token,
    )


# ── Reads ──────────────────────────────────────────────────────────────────────

MEMBER_READS = [
    "/projects/{project}/assets",
    "/projects/{project}/assets?folder_id={mixed}",
    "/projects/{project}/folders",
    "/projects/{project}/folders?parent_id=root",
    "/projects/{project}/folder-tree",
    "/assets/batch?ids={hero}&ids={hidden}",
    "/me/assets",
    "/assets/{hidden}",
    "/assets/{hidden}/versions",
    "/assets/{hidden}/comments",
    "/assets/{hidden}/stream",
    "/assets/{hidden}/downloads",
    "/projects/{project}/folders?parent_id={raw}",
    "/projects/{project}/share-links",
    "/share/{hidden_token}/details",
    "/share/{raw_token}/details",
    "/share/{project_token}/activity",
    "/me/notifications",
]

SHARE_READS = [
    "/share/{project_token}/assets",
    "/share/{project_token}/assets?folder_id={mixed}",
    "/share/{project_token}/assets?folder_id={raw}",
    "/share/{project_token}/stream/{hidden}",
    "/share/{project_token}/thumbnail/{hidden}",
    "/share/{project_token}/assets/{hidden}/versions",
    "/share/{project_token}/comments?asset_id={hidden}",
    "/share/{raw_token}",
    "/share/{raw_token}/assets",
    "/share/{hidden_token}",
    "/share/{hidden_token}/comments",
    "/share/{hidden_token}/stream/{hidden}",
    "/share/{multi_token}/assets",
    "/share/{multi_token}/stream/{hidden}",
]


@pytest.mark.parametrize("who", ["reviewer", "viewer"])
@pytest.mark.parametrize("template", MEMBER_READS)
def test_a_client_member_never_sees_a_hidden_video_or_its_folder(http, studio, who, template):
    response = http(getattr(studio, who)).get(_fmt(template, studio))
    assert response.status_code < 500, response.text
    assert _leaks(response, studio) == [], response.text


@pytest.mark.parametrize("caller", ["guest", "reviewer", "owner"])
@pytest.mark.parametrize("template", SHARE_READS)
def test_a_share_link_never_shows_a_hidden_video_or_its_folder(http, studio, caller, template):
    """Hidden wins over every kind of link, including one made for the hidden
    video itself or its folder, and whoever opens it."""
    user = None if caller == "guest" else getattr(studio, caller)
    response = http(user).get(_fmt(template, studio))
    assert response.status_code < 500, response.text
    assert _leaks(response, studio) == [], response.text


def test_a_client_still_sees_visible_videos_and_folders_with_something_to_show(http, studio):
    client = http(studio.reviewer)
    root_folders = {f["name"] for f in client.get(f"/projects/{studio.project.id}/folders?parent_id=root").json()}
    assert root_folders == {"Mixed", "Empty"}
    mixed = client.get(f"/projects/{studio.project.id}/assets?folder_id={studio.mixed.id}").json()
    assert [a["name"] for a in mixed] == ["mixed-shown"]
    listed = http(None).get(f"/share/{studio.project_link.token}/assets").json()
    assert {f["name"] for f in listed["subfolders"]} == {"Mixed", "Empty"}
    assert [a["name"] for a in listed["assets"]] == ["hero"]


@pytest.mark.parametrize("who", ["owner", "editor"])
def test_the_team_sees_hidden_videos_and_folders_marked_internal(http, studio, who):
    client = http(getattr(studio, who))
    folders = {f["name"] for f in client.get(f"/projects/{studio.project.id}/folders?parent_id=root").json()}
    assert folders == {HIDDEN_FOLDER, "Mixed", "Empty"}
    raw = client.get(f"/projects/{studio.project.id}/assets?folder_id={studio.raw.id}").json()
    assert [(a["name"], a["visibility"]) for a in raw] == [(HIDDEN_NAME, "internal")]
    assert client.get(f"/assets/{studio.raw_take.id}/comments").status_code == 200
    assert HIDDEN_COMMENT in client.get(f"/assets/{studio.raw_take.id}/comments").text


def test_a_folder_with_one_visible_video_deep_inside_is_visible(http, studio, seed, live_db):
    """Raw becomes visible to the client when anything below it is shown, and
    its hidden take stays hidden."""
    deep = seed.folder(studio.project, studio.owner, name="Deep", parent=studio.sub)
    seed.asset(studio.project, studio.owner, name="deep-shown", folder=deep)
    live_db.flush()
    client = http(studio.reviewer)
    root = {f["name"] for f in client.get(f"/projects/{studio.project.id}/folders?parent_id=root").json()}
    assert HIDDEN_FOLDER in root
    raw = client.get(f"/projects/{studio.project.id}/assets?folder_id={studio.raw.id}").json()
    assert raw == []


# ── Notifications and live events ──────────────────────────────────────────────

def test_a_public_comment_on_a_hidden_video_notifies_no_client(http, studio, live_db):
    from apps.api.models.activity import Notification
    import apps.api.routers.comments as comments_module

    studio.raw_take.created_by = studio.reviewer.id
    live_db.flush()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(comments_module, "send_task_safe", lambda *a, **k: None)
        response = http(studio.owner).post(f"/assets/{studio.raw_take.id}/comments", json={
            "version_id": str(studio.raw_v1.id), "body": "for the client, once shown", "visibility": "public",
            "mention_user_ids": [str(studio.viewer.id), str(studio.editor.id)],
        })
    assert response.status_code == 201, response.text
    told = {n.user_id for n in live_db.query(Notification).filter(Notification.comment_id == response.json()["id"])}
    assert studio.reviewer.id not in told and studio.viewer.id not in told
    assert studio.editor.id in told


def test_assigning_a_hidden_video_to_a_client_does_not_tell_them(http, studio, live_db):
    from apps.api.models.activity import Notification

    response = http(studio.owner).patch(f"/assets/{studio.raw_take.id}/assignment",
                                        json={"assignee_id": str(studio.reviewer.id)})
    assert response.status_code == 200, response.text
    from apps.api.models.activity import NotificationType
    assert live_db.query(Notification).filter(
        Notification.asset_id == studio.raw_take.id, Notification.user_id == studio.reviewer.id,
        Notification.type == NotificationType.assignment,
    ).count() == 0


def test_live_events_about_a_hidden_video_stay_on_the_internal_channel(studio, monkeypatch):
    from apps.api.ext import live

    project = studio.project.id
    hidden = {str(studio.raw_take.id)}
    monkeypatch.setattr(live, "_asset_is_internal", lambda asset_id: str(asset_id) in hidden)
    public_comment = SimpleNamespace(visibility="public", asset_id=studio.raw_take.id)
    assert live.comment_channel_key(project, public_comment) == f"{project}:internal"
    public_comment.asset_id = studio.hero.id
    assert live.comment_channel_key(project, public_comment) == project
    assert live.asset_channel_key(project, studio.raw_take) == f"{project}:internal"
    assert live.asset_channel_key(project, studio.hero) == project

    def broken(asset_id):
        raise RuntimeError("database is down")
    monkeypatch.setattr(live, "_asset_is_internal", broken)
    assert live.comment_channel_key(project, public_comment) == f"{project}:internal"


# ── Bulk: resolve, show, hide ──────────────────────────────────────────────────

def _post(client, path, body):
    return client.post(path, json=body)


def test_a_folder_in_a_selection_stands_for_every_video_below_it(http, studio):
    response = _post(http(studio.editor), f"/ext/projects/{studio.project.id}/bulk/resolve",
                     {"folder_ids": [str(studio.raw.id)], "asset_ids": [str(studio.hero.id)]})
    assert response.status_code == 200, response.text
    body = response.json()
    assert {a["name"] for a in body["assets"]} == {HIDDEN_NAME, HIDDEN_SUB_NAME, "hero"}
    assert (body["total"], body["hidden"], body["visible"]) == (3, 2, 1)


@pytest.mark.parametrize("who", ["reviewer", "viewer"])
def test_a_client_cannot_use_the_bulk_tools(http, studio, who):
    client = http(getattr(studio, who))
    base = f"/ext/projects/{studio.project.id}"
    sel = {"folder_ids": [str(studio.raw.id)]}
    for path, body in [
        ("/bulk/resolve", sel),
        ("/bulk/visibility", {"selection": sel, "visibility": "public"}),
        ("/bulk/visibility", {"selection": sel, "visibility": "internal"}),
        ("/bulk/publish-latest", {"selection": sel}),
        ("/bulk/direct-share", {"selection": sel, "user_id": str(who == "reviewer" and studio.viewer.id or studio.reviewer.id)}),
    ]:
        response = _post(client, base + path, body)
        assert response.status_code == 404, (path, response.text)
        assert _leaks(response, studio) == []
    assert client.get(base + "/folder-visibility").status_code == 404
    assert client.get(base + "/share-links/hidden").status_code == 404


def test_an_editor_can_hide_but_only_an_owner_can_show(http, studio):
    base = f"/ext/projects/{studio.project.id}/bulk/visibility"
    hide = {"selection": {"folder_ids": [str(studio.mixed.id)]}, "visibility": "internal"}
    response = _post(http(studio.editor), base, hide)
    assert response.status_code == 200, response.text
    assert response.json()["changed"] == 1 and response.json()["unchanged"] == 1
    show = {"selection": {"folder_ids": [str(studio.mixed.id)]}, "visibility": "public"}
    assert _post(http(studio.editor), base, show).status_code == 403
    assert _post(http(studio.owner), base, show).json()["changed"] == 2


def test_showing_a_hidden_folder_shows_everything_in_it_to_the_client(http, studio):
    client = http(studio.reviewer)
    url = f"/projects/{studio.project.id}/folders?parent_id=root"
    assert HIDDEN_FOLDER not in client.get(url).text
    response = _post(http(studio.owner), f"/ext/projects/{studio.project.id}/bulk/visibility",
                     {"selection": {"folder_ids": [str(studio.raw.id)]}, "visibility": "public"})
    assert response.json()["changed"] == 2
    assert HIDDEN_FOLDER in client.get(url).text
    sub = client.get(f"/projects/{studio.project.id}/assets?folder_id={studio.sub.id}").json()
    assert [a["name"] for a in sub] == [HIDDEN_SUB_NAME]
    assert HIDDEN_NAME in http(None).get(f"/share/{studio.raw_link.token}/assets").text


def test_hiding_tells_open_screens_with_ids_only_and_tells_the_gateway(http, studio, live_db):
    from apps.api.ext.models import ExtEvent

    client = http(studio.owner)
    _post(client, f"/ext/projects/{studio.project.id}/bulk/visibility",
          {"selection": {"asset_ids": [str(studio.hero.id)]}, "visibility": "internal"})
    project = str(studio.project.id)
    sent = [(c, e) for c, e, _ in http.published if e == "assets_visibility_changed"]
    assert sorted(sent) == [(project, "assets_visibility_changed"), (f"{project}:internal", "assets_visibility_changed")]
    for _, event, payload in http.published:
        if event == "assets_visibility_changed":
            assert set(payload) == {"asset_ids", "visibility"}
    event = live_db.query(ExtEvent).filter(ExtEvent.type == "asset.visibility_changed").one()
    assert event.payload["asset_ids"] == [str(studio.hero.id)]


def test_a_new_upload_by_an_editor_starts_hidden_and_by_an_owner_shown(http, studio, live_db, monkeypatch):
    from apps.api.models.asset import Asset
    import apps.api.routers.upload as upload_module

    monkeypatch.setattr(upload_module, "upload_guard_error", lambda db, size: None)
    monkeypatch.setattr(upload_module, "create_multipart_upload", lambda k, m: "upload-1")
    for who, expected in (("editor", "internal"), ("owner", "public")):
        response = http(getattr(studio, who)).post("/upload/initiate", json={
            "project_id": str(studio.project.id), "asset_name": f"new-{who}",
            "original_filename": "clip.mp4", "mime_type": "video/mp4", "file_size_bytes": 1000,
        })
        assert response.status_code == 200, response.text
        asset = live_db.query(Asset).filter(Asset.name == f"new-{who}").one()
        assert asset.visibility == expected


def test_folder_badges_count_hidden_videos_with_subfolders(http, studio):
    rows = http(studio.editor).get(f"/ext/projects/{studio.project.id}/folder-visibility").json()
    by_id = {r["folder_id"]: (r["total"], r["hidden"]) for r in rows}
    assert by_id[str(studio.raw.id)] == (2, 2)
    assert by_id[str(studio.sub.id)] == (1, 1)
    assert by_id[str(studio.mixed.id)] == (2, 1)
    assert by_id[str(studio.empty.id)] == (0, 0)


def test_a_selection_from_another_project_is_refused(http, studio, seed):
    other = seed.project(studio.owner, name="Other")
    foreign = seed.folder(other, studio.owner, name="theirs")
    response = _post(http(studio.owner), f"/ext/projects/{studio.project.id}/bulk/visibility",
                     {"selection": {"folder_ids": [str(foreign.id)]}, "visibility": "internal"})
    assert response.status_code == 404


# ── Bulk: publish latest ───────────────────────────────────────────────────────

def test_publish_latest_publishes_and_shows_and_skips_what_is_not_ready(http, studio, seed, live_db):
    from apps.api.models.asset import AssetVersion, ProcessingStatus

    v2, _ = seed.version(studio.mixed_shown, studio.editor, number=2, s3_keys=True)
    v2.visibility = "internal"
    v2b, _ = seed.version(studio.mixed_hidden, studio.editor, number=2, s3_keys=True)
    v2b.visibility = "internal"
    v2b.processing_status = ProcessingStatus.processing
    live_db.flush()

    assert _post(http(studio.editor), f"/ext/projects/{studio.project.id}/bulk/publish-latest",
                 {"selection": {"folder_ids": [str(studio.mixed.id)]}}).status_code == 403
    response = _post(http(studio.owner), f"/ext/projects/{studio.project.id}/bulk/publish-latest",
                     {"selection": {"folder_ids": [str(studio.mixed.id), str(studio.raw.id)]}})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["published"] == 1 and body["already"] == 2
    assert [(s["name"], s["reason"]) for s in body["skipped"]] == [(MIXED_HIDDEN_NAME, "not_ready")]
    assert body["shown_assets"] == 2           # the two Raw takes, whose v1 was already public
    live_db.expire_all()
    assert live_db.get(AssetVersion, v2.id).visibility == "public"
    assert studio.mixed_hidden.visibility == "internal"


# ── Bulk: share links ──────────────────────────────────────────────────────────

def test_adding_a_selection_to_a_link_skips_what_it_already_shows(http, studio, live_db):
    from apps.api.models.share import ShareLinkItem

    client = http(studio.editor)
    response = _post(client, f"/ext/share-links/{studio.raw_link.id}/items",
                     {"folder_ids": [str(studio.sub.id), str(studio.mixed.id)], "asset_ids": [str(studio.hero.id)]})
    assert response.status_code == 200, response.text
    assert response.json() == {"added": 2, "already_included": 1}   # Sub is inside Raw already
    items = live_db.query(ShareLinkItem).filter(ShareLinkItem.share_link_id == studio.raw_link.id).all()
    assert {(i.asset_id, i.folder_id) for i in items} == {
        (None, studio.raw.id), (None, studio.mixed.id), (studio.hero.id, None),
    }
    whole = _post(client, f"/ext/share-links/{studio.project_link.id}/items", {"asset_ids": [str(studio.hero.id)]})
    assert whole.json() == {"added": 0, "already_included": 1}


def test_links_list_how_many_hidden_videos_they_would_show(http, studio):
    rows = http(studio.owner).get(f"/ext/projects/{studio.project.id}/share-links/hidden").json()
    counts = {r["link_id"]: r["hidden"] for r in rows}
    assert counts == {
        str(studio.project_link.id): 3,
        str(studio.raw_link.id): 2,
        str(studio.hidden_asset_link.id): 1,
        str(studio.multi_link.id): 1,
    }


def test_bulk_link_settings_and_delete(http, studio, live_db, monkeypatch):
    import apps.api.ext.bulk as bulk_module

    ended = []
    monkeypatch.setattr(bulk_module, "delete_share_sessions", ended.append)
    client = http(studio.editor)
    url = f"/ext/projects/{studio.project.id}/share-links/bulk"
    ids = [str(studio.project_link.id), str(studio.raw_link.id)]
    response = _post(client, url, {"link_ids": ids, "is_enabled": False, "allow_download": True,
                                   "permission": "view", "expires_at": "2027-01-01T00:00:00Z"})
    assert response.json() == {"updated": 2, "deleted": 0}
    live_db.expire_all()
    for link in (studio.project_link, studio.raw_link):
        assert (link.is_enabled, link.allow_download, link.permission.value) == (False, True, "view")
        assert link.expires_at.year == 2027
    assert sorted(ended) == sorted([studio.project_link.token, studio.raw_link.token])

    assert _post(client, url, {"link_ids": ids, "clear_expiry": True}).status_code == 200
    live_db.expire_all()
    assert studio.raw_link.expires_at is None
    assert _post(client, url, {"link_ids": ids, "action": "delete"}).json() == {"updated": 0, "deleted": 2}
    live_db.expire_all()
    assert studio.raw_link.deleted_at is not None


def test_bulk_link_update_refuses_a_link_of_another_project(http, studio, seed, live_db):
    from apps.api.models.share import ShareLink, SharePermission

    other = seed.project(studio.owner, name="Other")
    foreign = ShareLink(token=f"tok-{uuid.uuid4().hex}", project_id=other.id, created_by=studio.owner.id,
                        permission=SharePermission.view, is_enabled=True)
    live_db.add(foreign)
    live_db.flush()
    response = _post(http(studio.owner), f"/ext/projects/{studio.project.id}/share-links/bulk",
                     {"link_ids": [str(studio.raw_link.id), str(foreign.id)], "is_enabled": False})
    assert response.status_code == 404
    live_db.expire_all()
    assert studio.raw_link.is_enabled is True


# ── Bulk: direct shares ────────────────────────────────────────────────────────

def test_bulk_direct_share_and_remove(http, studio, seed, live_db, monkeypatch):
    import apps.api.tasks.celery_app as celery_app
    from apps.api.models.share import AssetShare

    guest = seed.user(name="Freelance Colourist")
    sent = []
    monkeypatch.setattr(celery_app, "send_task_safe", lambda task, *a, **k: sent.append(k))
    client = http(studio.editor)
    sel = {"folder_ids": [str(studio.mixed.id)], "asset_ids": [str(studio.hero.id)]}
    response = _post(client, f"/ext/projects/{studio.project.id}/bulk/direct-share",
                     {"selection": sel, "email": guest.email, "permission": "comment"})
    assert response.json() == {"shared": 2, "removed": 0}, response.text
    rows = live_db.query(AssetShare).filter(AssetShare.shared_with_user_id == guest.id,
                                            AssetShare.deleted_at.is_(None)).all()
    assert {(r.asset_id, r.folder_id) for r in rows} == {(studio.hero.id, None), (None, studio.mixed.id)}
    assert [k["to_email"] for k in sent] == [guest.email]

    # The guest is client tier: the hidden video in Mixed stays out of sight.
    seen = http(guest).get(f"/projects/{studio.project.id}/assets?folder_id={studio.mixed.id}")
    assert MIXED_HIDDEN_NAME not in seen.text

    removed = _post(client, f"/ext/projects/{studio.project.id}/bulk/direct-share/remove",
                    {"selection": sel, "email": guest.email})
    assert removed.json() == {"shared": 0, "removed": 2}
    again = _post(client, f"/ext/projects/{studio.project.id}/bulk/direct-share",
                  {"selection": sel, "user_id": str(guest.id), "notify": False})
    assert again.json()["shared"] == 2
    live_db.expire_all()
    assert live_db.query(AssetShare).filter(AssetShare.shared_with_user_id == guest.id).count() == 2
