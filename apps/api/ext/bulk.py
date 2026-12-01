"""Bulk visibility and sharing: act on a selection of folders and videos at once.

A selection is a list of asset ids and folder ids from one project. A folder
stands for every live asset in it, its subfolders' included, so "hide this
folder" is "hide every video in it". Visibility lives on the asset alone
(`ext/visibility.py`); a folder has no switch, and the client tier simply does
not see a folder whose videos are all hidden.

Who may do what, as everywhere else in the fork:

    see a selection, hide, share links, direct shares   internal tier (owner, editor, admin)
    show to the client, publish versions                managers (owner, admin)

Every route answers a client as if the project did not exist (404).
"""
import uuid
from datetime import datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..database import get_db
from ..models.asset import Asset, AssetVersion
from ..models.folder import Folder
from ..models.share import AssetShare, ShareLink, ShareLinkItem, SharePermission
from ..models.user import User
from ..services import event_service
from ..services.permissions import require_live_project
from ..services.redis_service import delete_share_sessions
from . import events, live, visibility
from .auth import Actor, get_actor, require_user

router = APIRouter()

#: The most assets one bulk call may touch. Far above a real project; it is
#: there so a mistaken "whole project" on a huge instance fails fast.
MAX_ASSETS = 5000
MAX_IDS = 2000


# ── Schemas ────────────────────────────────────────────────────────────────────

class Selection(BaseModel):
    asset_ids: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_IDS)
    folder_ids: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_IDS)
    #: Instead of ids: every live asset in the project.
    whole_project: bool = False

    @model_validator(mode="after")
    def _not_empty(self):
        if not self.whole_project and not self.asset_ids and not self.folder_ids:
            raise ValueError("Select at least one folder or asset")
        return self


class SelectedAsset(BaseModel):
    id: uuid.UUID
    name: str
    folder_id: Optional[uuid.UUID]
    visibility: str
    latest_version_id: Optional[uuid.UUID] = None
    latest_version_number: Optional[int] = None
    latest_version_visibility: Optional[str] = None


class SelectionSummary(BaseModel):
    total: int
    hidden: int
    visible: int
    #: Visible assets whose newest version is still internal: what "Publish
    #: latest" would show.
    unpublished_latest: int
    assets: list[SelectedAsset]


class VisibilityChange(BaseModel):
    selection: Selection
    visibility: Literal["public", "internal"]


class VisibilityResult(BaseModel):
    changed: int
    unchanged: int
    asset_ids: list[uuid.UUID]


class PublishLatest(BaseModel):
    selection: Selection
    #: Also switch hidden assets to visible; without it a hidden asset's
    #: version is published but the client still cannot see the asset.
    show_assets: bool = True
    #: Publish although earlier comments are not fix-checked on the version.
    force: bool = False


class PublishSkip(BaseModel):
    asset_id: uuid.UUID
    name: str
    reason: Literal["no_version", "not_ready", "unchecked"]
    unchecked: int = 0


class PublishResult(BaseModel):
    published: int
    already: int
    shown_assets: int
    skipped: list[PublishSkip]


class AddToLink(BaseModel):
    asset_ids: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_IDS)
    folder_ids: list[uuid.UUID] = Field(default_factory=list, max_length=MAX_IDS)


class AddToLinkResult(BaseModel):
    added: int
    already_included: int


class LinkBulkUpdate(BaseModel):
    link_ids: list[uuid.UUID] = Field(min_length=1, max_length=500)
    action: Literal["update", "delete"] = "update"
    is_enabled: Optional[bool] = None
    permission: Optional[SharePermission] = None
    allow_download: Optional[bool] = None
    show_versions: Optional[bool] = None
    #: Set an expiry. To remove one, send `clear_expiry`.
    expires_at: Optional[datetime] = None
    clear_expiry: bool = False


class LinkBulkResult(BaseModel):
    updated: int
    deleted: int


class LinkHiddenCount(BaseModel):
    link_id: uuid.UUID
    hidden: int


class DirectShareBulk(BaseModel):
    selection: Selection
    user_id: Optional[uuid.UUID] = None
    email: Optional[str] = None
    team_id: Optional[uuid.UUID] = None
    permission: SharePermission = SharePermission.view
    #: Email the person once about the whole selection.
    notify: bool = True

    @model_validator(mode="after")
    def _one_target(self):
        if sum(x is not None for x in (self.user_id, self.email, self.team_id)) != 1:
            raise ValueError("Give exactly one of user_id, email or team_id")
        return self


class DirectShareBulkRemove(BaseModel):
    selection: Selection
    user_id: Optional[uuid.UUID] = None
    email: Optional[str] = None
    team_id: Optional[uuid.UUID] = None

    @model_validator(mode="after")
    def _one_target(self):
        if sum(x is not None for x in (self.user_id, self.email, self.team_id)) != 1:
            raise ValueError("Give exactly one of user_id, email or team_id")
        return self


class DirectShareBulkResult(BaseModel):
    shared: int
    removed: int


class FolderVisibility(BaseModel):
    folder_id: uuid.UUID
    #: Live assets in the folder and every subfolder.
    total: int
    hidden: int


# ── Access ─────────────────────────────────────────────────────────────────────

def _internal_user(db: Session, project_id: uuid.UUID, actor: Actor) -> User:
    user = require_user(actor)
    require_live_project(db, project_id)
    if not visibility.sees_internal(db, project_id, user):
        raise HTTPException(status_code=404, detail="Not found")
    return user


def _manager(db: Session, project_id: uuid.UUID, actor: Actor) -> User:
    user = _internal_user(db, project_id, actor)
    if not visibility.is_manager(db, project_id, user):
        raise HTTPException(status_code=403, detail="Only a project owner or an admin can show things to the client")
    return user


# ── Expanding a selection ──────────────────────────────────────────────────────

def _subtree_ids(db: Session, project_id: uuid.UUID, folder_ids: list[uuid.UUID]) -> list[uuid.UUID]:
    """The given live folders of the project and every live folder below them.
    A folder id that is not a live folder of this project is refused."""
    if not folder_ids:
        return []
    wanted = set(folder_ids)
    found = {
        row[0] for row in db.query(Folder.id).filter(
            Folder.id.in_(wanted), Folder.project_id == project_id, Folder.deleted_at.is_(None),
        ).all()
    }
    if found != wanted:
        raise HTTPException(status_code=404, detail="Folder not found in this project")
    f = Folder.__table__
    down = select(f.c.id).where(f.c.id.in_(found)).cte("ext_bulk_down", recursive=True)
    child = f.alias("ext_bulk_child")
    down = down.union(
        select(child.c.id)
        .select_from(child.join(down, child.c.parent_id == down.c.id))
        .where(child.c.deleted_at.is_(None))
    )
    return [row[0] for row in db.execute(select(down.c.id)).all()]


def expand(db: Session, project_id: uuid.UUID, selection: Selection) -> list[Asset]:
    """The live assets a selection stands for, in name order."""
    query = db.query(Asset).filter(Asset.project_id == project_id, Asset.deleted_at.is_(None))
    if not selection.whole_project:
        folders = _subtree_ids(db, project_id, selection.folder_ids)
        conditions = []
        if selection.asset_ids:
            conditions.append(Asset.id.in_(set(selection.asset_ids)))
        if folders:
            conditions.append(Asset.folder_id.in_(folders))
        from sqlalchemy import or_
        query = query.filter(or_(*conditions))
    assets = query.order_by(Asset.name, Asset.id).limit(MAX_ASSETS + 1).all()
    if len(assets) > MAX_ASSETS:
        raise HTTPException(status_code=413, detail=f"More than {MAX_ASSETS} assets selected")
    if not selection.whole_project and selection.asset_ids:
        missing = set(selection.asset_ids) - {a.id for a in assets}
        if missing:
            raise HTTPException(status_code=404, detail="Asset not found in this project")
    return assets


def _latest_versions(db: Session, asset_ids: list[uuid.UUID]) -> dict[uuid.UUID, AssetVersion]:
    """Each asset's newest live version, internal ones included."""
    if not asset_ids:
        return {}
    newest = (
        db.query(AssetVersion.asset_id, func.max(AssetVersion.version_number).label("n"))
        .filter(AssetVersion.asset_id.in_(asset_ids), AssetVersion.deleted_at.is_(None))
        .group_by(AssetVersion.asset_id)
        .subquery()
    )
    rows = (
        db.query(AssetVersion)
        .join(newest, (AssetVersion.asset_id == newest.c.asset_id) & (AssetVersion.version_number == newest.c.n))
        .filter(AssetVersion.deleted_at.is_(None))
        .all()
    )
    return {v.asset_id: v for v in rows}


def _announce_visibility(db: Session, project_id: uuid.UUID, asset_ids: list[uuid.UUID], value: str) -> None:
    """After the commit: forget cached answers, and tell open screens to reload.
    Ids only, on the client channel too: a client's screen has to drop what it
    could see a moment ago, or load what it can see now."""
    for aid in asset_ids:
        live.forget_asset(aid)
    payload = {"asset_ids": [str(a) for a in asset_ids], "visibility": value}
    event_service.publish_sync(project_id, "assets_visibility_changed", payload)
    event_service.publish_sync(live.channel_key(project_id, internal=True), "assets_visibility_changed", payload)


# ── Routes: visibility ─────────────────────────────────────────────────────────

@router.post("/projects/{project_id}/bulk/resolve", response_model=SelectionSummary)
def resolve_selection(
    project_id: uuid.UUID, selection: Selection,
    db: Session = Depends(get_db), actor: Actor = Depends(get_actor),
):
    """What a selection stands for, before acting on it: how many videos, how
    many hidden, how many with an unpublished newest version."""
    _internal_user(db, project_id, actor)
    assets = expand(db, project_id, selection)
    latest = _latest_versions(db, [a.id for a in assets])
    items = []
    for a in assets:
        v = latest.get(a.id)
        items.append(SelectedAsset(
            id=a.id, name=a.name, folder_id=a.folder_id, visibility=a.visibility,
            latest_version_id=v.id if v else None,
            latest_version_number=v.version_number if v else None,
            latest_version_visibility=v.visibility if v else None,
        ))
    hidden = sum(1 for a in assets if a.visibility == visibility.INTERNAL)
    return SelectionSummary(
        total=len(assets), hidden=hidden, visible=len(assets) - hidden,
        unpublished_latest=sum(1 for i in items if i.latest_version_visibility == visibility.INTERNAL),
        assets=items,
    )


@router.post("/projects/{project_id}/bulk/visibility", response_model=VisibilityResult)
def set_visibility(
    project_id: uuid.UUID, body: VisibilityChange,
    db: Session = Depends(get_db), actor: Actor = Depends(get_actor),
):
    """Show to or hide from the client every asset in the selection. Hiding is
    open to the internal tier; showing is a manager's."""
    if body.visibility == visibility.PUBLIC:
        user = _manager(db, project_id, actor)
    else:
        user = _internal_user(db, project_id, actor)
    assets = expand(db, project_id, body.selection)
    changed = [a for a in assets if a.visibility != body.visibility]
    for a in changed:
        a.visibility = body.visibility
    if changed:
        events.emit(db, events.ASSET_VISIBILITY_CHANGED, project_id, {
            "asset_ids": [a.id for a in changed], "visibility": body.visibility, "changed_by": user.id,
        })
    db.commit()
    events.dispatch()
    if changed:
        _announce_visibility(db, project_id, [a.id for a in changed], body.visibility)
    return VisibilityResult(
        changed=len(changed), unchanged=len(assets) - len(changed), asset_ids=[a.id for a in changed],
    )


@router.post("/projects/{project_id}/bulk/publish-latest", response_model=PublishResult)
def publish_latest(
    project_id: uuid.UUID, body: PublishLatest,
    db: Session = Depends(get_db), actor: Actor = Depends(get_actor),
):
    """Publish each selected asset's newest version to the client, and with
    `show_assets` show the asset too. Versions that cannot be published are
    listed in `skipped`, the rest go ahead."""
    from .router import announce_published, publish_one

    user = _manager(db, project_id, actor)
    assets = expand(db, project_id, body.selection)
    latest = _latest_versions(db, [a.id for a in assets])
    published, already, shown, skipped = [], 0, [], []
    for a in assets:
        v = latest.get(a.id)
        if v is None:
            skipped.append(PublishSkip(asset_id=a.id, name=a.name, reason="no_version"))
            continue
        outcome, left = publish_one(db, v, a, user, force=body.force)
        if outcome in ("not_ready", "unchecked"):
            skipped.append(PublishSkip(asset_id=a.id, name=a.name, reason=outcome, unchecked=left))
            continue
        if outcome == "published":
            published.append((a, v))
        else:
            already += 1
        if body.show_assets and a.visibility != visibility.PUBLIC:
            a.visibility = visibility.PUBLIC
            shown.append(a.id)
    if shown:
        events.emit(db, events.ASSET_VISIBILITY_CHANGED, project_id, {
            "asset_ids": shown, "visibility": visibility.PUBLIC, "changed_by": user.id,
        })
    db.commit()
    events.dispatch()
    if published or shown:
        event_service.publish_sync(live.channel_key(project_id, internal=True), "review_tasks_changed", {})
    if shown:
        _announce_visibility(db, project_id, shown, visibility.PUBLIC)
    for a, v in published:
        announce_published(a, v)
    return PublishResult(published=len(published), already=already, shown_assets=len(shown), skipped=skipped)


@router.get("/projects/{project_id}/folder-visibility", response_model=list[FolderVisibility])
def folder_visibility(
    project_id: uuid.UUID,
    db: Session = Depends(get_db), actor: Actor = Depends(get_actor),
):
    """For every live folder of the project: how many videos it holds, its
    subfolders' included, and how many of them are hidden. The badge on a
    folder card ("all hidden", "3 of 12 hidden") comes from here."""
    _internal_user(db, project_id, actor)
    folders = db.query(Folder.id, Folder.parent_id).filter(
        Folder.project_id == project_id, Folder.deleted_at.is_(None),
    ).all()
    parent = {fid: pid for fid, pid in folders}
    counts = db.query(Asset.folder_id, Asset.visibility, func.count(Asset.id)).filter(
        Asset.project_id == project_id, Asset.deleted_at.is_(None), Asset.folder_id.is_not(None),
    ).group_by(Asset.folder_id, Asset.visibility).all()
    total = {fid: 0 for fid in parent}
    hidden = {fid: 0 for fid in parent}
    for folder_id, vis, n in counts:
        seen = set()
        cur = folder_id
        while cur in parent and cur not in seen:  # a live chain only; a cycle never loops
            seen.add(cur)
            total[cur] += n
            if vis == visibility.INTERNAL:
                hidden[cur] += n
            cur = parent[cur]
    return [FolderVisibility(folder_id=f, total=total[f], hidden=hidden[f]) for f in parent]


# ── Routes: share links ────────────────────────────────────────────────────────

def _link(db: Session, link_id: uuid.UUID) -> tuple[ShareLink, uuid.UUID]:
    link = db.query(ShareLink).filter(ShareLink.id == link_id, ShareLink.deleted_at.is_(None)).first()
    if link is None:
        raise HTTPException(status_code=404, detail="Share link not found")
    project_id = link.project_id
    if project_id is None and link.asset_id is not None:
        project_id = db.query(Asset.project_id).filter(Asset.id == link.asset_id).scalar()
    if project_id is None and link.folder_id is not None:
        project_id = db.query(Folder.project_id).filter(Folder.id == link.folder_id).scalar()
    if project_id is None:
        raise HTTPException(status_code=404, detail="Share link not found")
    return link, project_id


def _ancestors(db: Session, folder_id: Optional[uuid.UUID]) -> set[uuid.UUID]:
    """`folder_id` and every folder above it."""
    out: set[uuid.UUID] = set()
    cur = folder_id
    while cur is not None and cur not in out:
        out.add(cur)
        cur = db.query(Folder.parent_id).filter(Folder.id == cur).scalar()
    return out


@router.post("/share-links/{link_id}/items", response_model=AddToLinkResult)
def add_to_link(
    link_id: uuid.UUID, body: AddToLink,
    db: Session = Depends(get_db), actor: Actor = Depends(get_actor),
):
    """Add folders and assets to an existing share link, as upstream's
    add-asset does one at a time: a single-asset or single-folder link becomes a
    multi-item link, and anything the link already shows (itself, or through a
    folder above it, or a whole-project link) is left alone."""
    link, project_id = _link(db, link_id)
    _internal_user(db, project_id, actor)
    if not body.asset_ids and not body.folder_ids:
        raise HTTPException(status_code=400, detail="Select at least one folder or asset")
    expand(db, project_id, Selection(asset_ids=body.asset_ids, folder_ids=body.folder_ids))  # validates ids

    whole_project = (
        link.project_id is not None and link.asset_id is None and link.folder_id is None
        and db.query(ShareLinkItem.id).filter(ShareLinkItem.share_link_id == link.id).first() is None
    )
    if whole_project:
        return AddToLinkResult(added=0, already_included=len(set(body.asset_ids)) + len(set(body.folder_ids)))

    # To multi-item mode, as upstream does.
    if link.asset_id is not None:
        db.add(ShareLinkItem(share_link_id=link.id, asset_id=link.asset_id))
        link.asset_id = None
    elif link.folder_id is not None:
        db.add(ShareLinkItem(share_link_id=link.id, folder_id=link.folder_id))
        link.folder_id = None
    link.project_id = project_id
    db.flush()

    items = db.query(ShareLinkItem.asset_id, ShareLinkItem.folder_id).filter(
        ShareLinkItem.share_link_id == link.id,
    ).all()
    linked_assets = {a for a, _ in items if a is not None}
    linked_folders = {f for _, f in items if f is not None}

    added = already = 0
    for fid in dict.fromkeys(body.folder_ids):
        if _ancestors(db, fid) & linked_folders:
            already += 1
            continue
        db.add(ShareLinkItem(share_link_id=link.id, folder_id=fid))
        linked_folders.add(fid)
        added += 1
    for aid in dict.fromkeys(body.asset_ids):
        folder_id = db.query(Asset.folder_id).filter(Asset.id == aid).scalar()
        if aid in linked_assets or (_ancestors(db, folder_id) & linked_folders):
            already += 1
            continue
        db.add(ShareLinkItem(share_link_id=link.id, asset_id=aid))
        linked_assets.add(aid)
        added += 1
    db.commit()
    return AddToLinkResult(added=added, already_included=already)


@router.post("/projects/{project_id}/share-links/bulk", response_model=LinkBulkResult)
def bulk_update_links(
    project_id: uuid.UUID, body: LinkBulkUpdate,
    db: Session = Depends(get_db), actor: Actor = Depends(get_actor),
):
    """Change or delete several share links of the project at once: turn on or
    off, permission, downloads, versions, expiry. A link from another project
    in the list fails the whole call."""
    _internal_user(db, project_id, actor)
    links = []
    for lid in dict.fromkeys(body.link_ids):
        link, pid = _link(db, lid)
        if pid != project_id:
            raise HTTPException(status_code=404, detail="Share link not found")
        links.append(link)

    ended: list[str] = []
    if body.action == "delete":
        now = datetime.now(timezone.utc)
        for link in links:
            link.deleted_at = now
            ended.append(link.token)
        db.commit()
        for token in ended:
            delete_share_sessions(token)
        return LinkBulkResult(updated=0, deleted=len(links))

    for link in links:
        if body.is_enabled is not None:
            if body.is_enabled is False and link.is_enabled:
                ended.append(link.token)
            link.is_enabled = body.is_enabled
        if body.permission is not None:
            link.permission = body.permission
        if body.allow_download is not None:
            link.allow_download = body.allow_download
        if body.show_versions is not None:
            link.show_versions = body.show_versions
        if body.clear_expiry:
            link.expires_at = None
        elif body.expires_at is not None:
            link.expires_at = body.expires_at
    db.commit()
    for token in ended:
        delete_share_sessions(token)
    return LinkBulkResult(updated=len(links), deleted=0)


@router.get("/projects/{project_id}/share-links/hidden", response_model=list[LinkHiddenCount])
def links_hidden_counts(
    project_id: uuid.UUID,
    db: Session = Depends(get_db), actor: Actor = Depends(get_actor),
):
    """For each live share link of the project that reaches a hidden asset: how
    many hidden assets it would show if they were visible. Hidden wins, so the
    link's visitors do not see them; the team sees the count in the link list."""
    _internal_user(db, project_id, actor)
    hidden = db.query(Asset.id, Asset.folder_id).filter(
        Asset.project_id == project_id, Asset.deleted_at.is_(None), Asset.visibility == visibility.INTERNAL,
    ).all()
    if not hidden:
        return []
    ancestors = {aid: _ancestors(db, fid) for aid, fid in hidden}

    asset_links = db.query(ShareLink).join(Asset, Asset.id == ShareLink.asset_id).filter(
        Asset.project_id == project_id, ShareLink.deleted_at.is_(None),
    ).all()
    folder_links = db.query(ShareLink).join(Folder, Folder.id == ShareLink.folder_id).filter(
        Folder.project_id == project_id, ShareLink.deleted_at.is_(None),
    ).all()
    project_links = db.query(ShareLink).filter(
        ShareLink.project_id == project_id, ShareLink.deleted_at.is_(None),
    ).all()

    out = []
    for link in {l.id: l for l in asset_links + folder_links + project_links}.values():
        if link.asset_id is not None:
            n = sum(1 for aid, _ in hidden if aid == link.asset_id)
        elif link.folder_id is not None:
            n = sum(1 for aid, _ in hidden if link.folder_id in ancestors[aid])
        else:
            items = db.query(ShareLinkItem.asset_id, ShareLinkItem.folder_id).filter(
                ShareLinkItem.share_link_id == link.id,
            ).all()
            if not items:
                n = len(hidden)
            else:
                a_ids = {a for a, _ in items if a is not None}
                f_ids = {f for _, f in items if f is not None}
                n = sum(1 for aid, _ in hidden if aid in a_ids or ancestors[aid] & f_ids)
        if n:
            out.append(LinkHiddenCount(link_id=link.id, hidden=n))
    return out


# ── Routes: direct shares with people ──────────────────────────────────────────

def _targets(db: Session, project_id: uuid.UUID, selection: Selection) -> tuple[list[uuid.UUID], list[uuid.UUID]]:
    """(asset ids, folder ids) to share. A folder is shared as a folder, so what
    is added to it later is shared too, as upstream's folder share does."""
    if selection.whole_project:
        raise HTTPException(status_code=400, detail="Add the person to the project instead")
    expand(db, project_id, selection)  # validates ids
    return list(dict.fromkeys(selection.asset_ids)), list(dict.fromkeys(selection.folder_ids))


@router.post("/projects/{project_id}/bulk/direct-share", response_model=DirectShareBulkResult)
def bulk_direct_share(
    project_id: uuid.UUID, body: DirectShareBulk,
    db: Session = Depends(get_db), actor: Actor = Depends(get_actor),
):
    """Give one person or team direct access to every selected folder and
    asset, with one email for the lot. Hidden assets are shared too, and stay
    out of sight until they are shown."""
    from ..routers.share import _frontend_base
    from ..services.auth_service import get_user_by_email
    from ..tasks.email_tasks import send_share_email
    from ..tasks.celery_app import send_task_safe

    user = _internal_user(db, project_id, actor)
    assets, folders = _targets(db, project_id, body.selection)
    target_user_id = body.user_id
    if body.email is not None:
        found = get_user_by_email(db, body.email)
        if found is None:
            raise HTTPException(status_code=404, detail="User not found with that email")
        target_user_id = found.id

    def upsert(**target):
        who = (
            AssetShare.shared_with_user_id == target_user_id if target_user_id
            else AssetShare.shared_with_team_id == body.team_id
        )
        key = AssetShare.asset_id == target["asset_id"] if "asset_id" in target else AssetShare.folder_id == target["folder_id"]
        row = db.query(AssetShare).filter(key, who).first()
        if row is not None:
            row.deleted_at = None
            row.permission = body.permission
            return
        db.add(AssetShare(
            shared_with_user_id=target_user_id, shared_with_team_id=body.team_id,
            permission=body.permission, shared_by=user.id, **target,
        ))

    for aid in assets:
        upsert(asset_id=aid)
    for fid in folders:
        upsert(folder_id=fid)
    db.commit()

    count = len(assets) + len(folders)
    if body.notify and target_user_id is not None:
        shared_user = db.query(User).filter(User.id == target_user_id).first()
        if shared_user is not None:
            send_task_safe(
                send_share_email,
                to_email=shared_user.email,
                sharer_name=user.name or user.email,
                asset_name=f"{count} item{'s' if count != 1 else ''}",
                asset_link=f"{_frontend_base()}/projects/{project_id}",
                permission=body.permission.value,
            )
    return DirectShareBulkResult(shared=count, removed=0)


@router.post("/projects/{project_id}/bulk/direct-share/remove", response_model=DirectShareBulkResult)
def bulk_direct_share_remove(
    project_id: uuid.UUID, body: DirectShareBulkRemove,
    db: Session = Depends(get_db), actor: Actor = Depends(get_actor),
):
    """Take one person's or team's direct access away from every selected
    folder and asset. Access through the project or a share link is not touched."""
    from ..services.auth_service import get_user_by_email

    _internal_user(db, project_id, actor)
    assets, folders = _targets(db, project_id, body.selection)
    user_id = body.user_id
    if body.email is not None:
        found = get_user_by_email(db, body.email)
        # Nobody by that email has nothing to lose: answered like no shares.
        if found is None:
            return DirectShareBulkResult(shared=0, removed=0)
        user_id = found.id
    who = (
        AssetShare.shared_with_user_id == user_id if user_id
        else AssetShare.shared_with_team_id == body.team_id
    )
    scope = []
    if assets:
        scope.append(AssetShare.asset_id.in_(assets))
    if folders:
        scope.append(AssetShare.folder_id.in_(folders))
    from sqlalchemy import or_
    rows = db.query(AssetShare).filter(who, or_(*scope), AssetShare.deleted_at.is_(None)).all()
    now = datetime.now(timezone.utc)
    for row in rows:
        row.deleted_at = now
    db.commit()
    return DirectShareBulkResult(shared=0, removed=len(rows))
