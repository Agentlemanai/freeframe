"""Client / internal visibility, enforced in the database queries.

A comment, a version or a whole asset (a video, with every version and
comment on it) is either `public` (the client may see it) or `internal` (the
team only). A folder has no setting of its own: the client tier does not see a
folder whose videos, its subfolders' included, are all internal. An empty
folder stays visible, as upstream. Who is "the team" is decided per project:

    internal tier   project owner or editor, or an instance admin
    client tier     everyone else who can reach the project: reviewer, viewer,
                    a direct share, a public project's visitors, a share link,
                    a guest

The rule is not applied by each endpoint. Every request's database session
carries a *viewer* (`Session.info`), and one `do_orm_execute` listener adds the
visibility condition to every ORM SELECT that touches `Comment`,
`AssetVersion`, `Asset` or `Folder`. An endpoint that forgets to filter still
cannot return an internal row to a client, which is the point: upstream has
some sixty queries on these tables and gains more with every release. The
comments and versions of an internal asset are filtered too, so an endpoint
that reads them by id without loading the asset gives nothing away either.

The conditions are built on the Core tables (`Asset.__table__`, …), not the
ORM classes, so the listener does not filter its own subqueries.

The viewer of a session:

    (unset)        no filter. Celery tasks, scripts, the event stream's own
                   short-lived sessions. Never a request session.
    PUBLIC_ONLY    only `public` rows. Every request session starts here
                   (`database.get_db`), and a share link puts it back
                   (`permissions.validate_share_link`), so an owner looking at
                   their own share link sees what the client sees.
    a user         `public` rows, plus `internal` rows of projects where the
                   user is on the internal tier. Set when the request
                   authenticates (`middleware.auth`).
    SEE_ALL        no filter. An instance admin, or the gateway token.
"""
import uuid
from typing import Optional

from sqlalchemy import and_, event, not_, or_, select
from sqlalchemy.orm import Session, with_loader_criteria

from ..models.asset import Asset, AssetVersion
from ..models.comment import Comment
from ..models.folder import Folder
from ..models.project import ProjectMember, ProjectRole

PUBLIC = "public"
INTERNAL = "internal"
VISIBILITIES = (PUBLIC, INTERNAL)

#: Project roles that see internal comments and versions.
INTERNAL_ROLES = (ProjectRole.owner, ProjectRole.editor)
#: Project roles that may show something to the client: publish a version, make
#: a comment client-visible, approve or reject a task.
MANAGER_ROLES = (ProjectRole.owner,)

_VIEWER_KEY = "ext_viewer"
#: Execution option for the few queries that must count every row whoever
#: asks: `query.execution_options(**{UNFILTERED: True})`. Bookkeeping only
#: (the next version number); never for a query whose rows are returned.
UNFILTERED = "ext_unfiltered"
_SEE_ALL = "all"
_PUBLIC_ONLY = "public"


# ── Binding a viewer to a session ──────────────────────────────────────────────

def _info(db) -> Optional[dict]:
    """`Session.info`, or None for the unit tests' MagicMock session."""
    info = getattr(db, "info", None)
    return info if isinstance(info, dict) else None


def bind_public(db) -> None:
    """Only `public` rows from here on. Idempotent, and it wins over a user
    already bound: a share link is a client's view whoever opens it."""
    info = _info(db)
    if info is not None:
        info[_VIEWER_KEY] = _PUBLIC_ONLY


def bind_user(db, user) -> None:
    """Rows this user's project roles allow. An instance admin sees everything."""
    info = _info(db)
    if info is None or user is None:
        return
    if getattr(user, "is_superadmin", False) is True:
        info[_VIEWER_KEY] = _SEE_ALL
    else:
        info[_VIEWER_KEY] = user.id


def bind_all(db) -> None:
    """No filter. For the gateway token, which reads internal data by design."""
    info = _info(db)
    if info is not None:
        info[_VIEWER_KEY] = _SEE_ALL


def unbind(db) -> None:
    """Back to no filter. For a test that calls a route on its own session and
    then reads that session to check what was stored; a request's session is
    never reused, so nothing in the app calls this."""
    info = _info(db)
    if info is not None:
        info.pop(_VIEWER_KEY, None)


# ── The filter ─────────────────────────────────────────────────────────────────

_assets = Asset.__table__
_folders = Folder.__table__
_members = ProjectMember.__table__


def _internal_projects(user_id: uuid.UUID):
    """Ids of the projects where `user_id` is on the internal tier."""
    return (
        select(_members.c.project_id)
        .where(
            _members.c.user_id == user_id,
            _members.c.deleted_at.is_(None),
            _members.c.role.in_(INTERNAL_ROLES),
        )
    )


def _internal_assets(user_id: uuid.UUID):
    """Ids of the assets in projects where `user_id` is on the internal tier."""
    return select(_assets.c.id).where(_assets.c.project_id.in_(_internal_projects(user_id)))


def _hidden_assets():
    """Ids of the assets switched to internal, live or not."""
    return select(_assets.c.id).where(_assets.c.visibility == INTERNAL)


def _folders_above(seed, name: str):
    """`seed`'s folder ids and every folder above them."""
    up = seed.cte(name, recursive=True)
    parent = _folders.alias(f"{name}_parent")
    return up.union(
        select(parent.c.parent_id.label("id"))
        .select_from(parent.join(up, parent.c.id == up.c.id))
        .where(parent.c.parent_id.is_not(None))
    )


def _hidden_folders():
    """Ids of the folders whose live assets, subfolders' included, are all
    internal: at least one internal asset below, and no public one.

    Only projects that have an internal asset at all are walked for public
    assets, so a project that never hides anything costs one index lookup.
    """
    live_hidden = and_(
        _assets.c.visibility == INTERNAL,
        _assets.c.deleted_at.is_(None),
        _assets.c.folder_id.is_not(None),
    )
    with_hidden = select(_assets.c.project_id).where(live_hidden)
    hidden_up = _folders_above(select(_assets.c.folder_id.label("id")).where(live_hidden), "ext_hidden_up")
    shown_up = _folders_above(
        select(_assets.c.folder_id.label("id")).where(
            _assets.c.visibility != INTERNAL,
            _assets.c.deleted_at.is_(None),
            _assets.c.folder_id.is_not(None),
            _assets.c.project_id.in_(with_hidden),
        ),
        "ext_shown_up",
    )
    return select(hidden_up.c.id).except_(select(shown_up.c.id))


def _criteria(viewer):
    """(comment, version, asset, folder) conditions for this viewer."""
    hidden_assets = _hidden_assets()
    comment = and_(Comment.visibility != INTERNAL, Comment.asset_id.not_in(hidden_assets))
    version = and_(AssetVersion.visibility != INTERNAL, AssetVersion.asset_id.not_in(hidden_assets))
    asset = Asset.visibility != INTERNAL
    folder = not_(Folder.id.in_(_hidden_folders()))
    if viewer == _PUBLIC_ONLY:
        return comment, version, asset, folder
    projects = _internal_projects(viewer)
    assets = _internal_assets(viewer)
    return (
        or_(comment, Comment.asset_id.in_(assets)),
        or_(version, AssetVersion.asset_id.in_(assets)),
        or_(asset, Asset.project_id.in_(projects)),
        or_(folder, Folder.project_id.in_(projects)),
    )


@event.listens_for(Session, "do_orm_execute")
def _apply_visibility(state) -> None:
    # A refresh of an object the session already holds is a column load. It must
    # not be filtered: the author of a new internal comment is handed their own
    # row back even on a session that could not have selected it.
    if not state.is_select or state.is_column_load or state.is_relationship_load:
        return
    if state.execution_options.get(UNFILTERED):
        return
    viewer = state.session.info.get(_VIEWER_KEY)
    if viewer is None or viewer == _SEE_ALL:
        return
    comment_rule, version_rule, asset_rule, folder_rule = _criteria(viewer)
    state.statement = state.statement.options(
        with_loader_criteria(Comment, comment_rule, include_aliases=True),
        with_loader_criteria(AssetVersion, version_rule, include_aliases=True),
        with_loader_criteria(Asset, asset_rule, include_aliases=True),
        with_loader_criteria(Folder, folder_rule, include_aliases=True),
    )


# ── Questions the endpoints ask ────────────────────────────────────────────────

def _role(db, project_id: uuid.UUID, user) -> Optional[ProjectRole]:
    if user is None:
        return None
    row = db.query(ProjectMember.role).filter(
        ProjectMember.project_id == project_id,
        ProjectMember.user_id == user.id,
        ProjectMember.deleted_at.is_(None),
    ).first()
    return row[0] if row else None


def is_admin(user) -> bool:
    return getattr(user, "is_superadmin", False) is True


def sees_internal(db, project_id: uuid.UUID, user) -> bool:
    """Whether `user` is on the project's internal tier."""
    if user is None:
        return False
    return is_admin(user) or _role(db, project_id, user) in INTERNAL_ROLES


def is_manager(db, project_id: uuid.UUID, user) -> bool:
    """Whether `user` may publish to the client and approve work on the project."""
    if user is None:
        return False
    return is_admin(user) or _role(db, project_id, user) in MANAGER_ROLES


def comment_visibility_for(
    db, project_id: uuid.UUID, user, requested: Optional[str], parent: Optional[Comment] = None,
) -> str:
    """The visibility a new comment by `user` is stored with.

    - A reply under an internal comment is internal, whoever writes it.
    - The client tier always writes public. It cannot ask for internal: the
      request is refused upstream of here for a share link, and downgraded to
      public would be the unsafe direction, so it is refused here too.
    - An editor always writes internal. A request for public is stored as
      internal rather than refused, so a client that predates this rule (the
      composer sends "public" unless toggled) keeps working, in the safe
      direction.
    - A manager gets what they ask for, and internal when they do not say.
    """
    from fastapi import HTTPException

    if parent is not None and parent.visibility == INTERNAL:
        return INTERNAL
    if not sees_internal(db, project_id, user):
        if requested == INTERNAL:
            raise HTTPException(status_code=403, detail="Internal comments are for the project team")
        return PUBLIC
    if not is_manager(db, project_id, user):
        return INTERNAL
    return requested if requested in VISIBILITIES else INTERNAL


def version_visibility_for(db, project_id: uuid.UUID, user) -> str:
    """The visibility a version uploaded by `user` starts with.

    A client's upload is theirs to see. A team upload is internal until a
    manager publishes it, except a manager's own, which is published already:
    they are the one who would press the button.
    """
    if sees_internal(db, project_id, user) and not is_manager(db, project_id, user):
        return INTERNAL
    return PUBLIC


def asset_is_internal(db, asset_id) -> bool:
    """Whether the asset is switched to internal, whoever asks. Bookkeeping for
    notifications and live events: never filtered by the session's viewer."""
    if asset_id is None:
        return False
    row = (
        db.query(Asset.visibility)
        .filter(Asset.id == asset_id)
        .execution_options(**{UNFILTERED: True})
        .first()
    )
    return row is not None and row[0] == INTERNAL


def may_see_asset(db, asset, user_or_id) -> bool:
    """Whether a notification or an email about `asset` may go to this user.
    Access to the project is the caller's question, as in `may_see_comment`."""
    if getattr(asset, "visibility", PUBLIC) != INTERNAL:
        return True
    user = user_or_id
    if isinstance(user_or_id, uuid.UUID):
        from ..models.user import User
        user = db.query(User).filter(User.id == user_or_id).first()
    return sees_internal(db, asset.project_id, user)


def may_see_comment(db, project_id: uuid.UUID, comment, user_or_id) -> bool:
    """Whether a notification or an email about `comment` may go to this user.

    Access to the asset is the caller's question; this one is only about the
    internal tier, so that a client is never told an internal comment exists.
    """
    if comment.visibility != INTERNAL and not asset_is_internal(db, comment.asset_id):
        return True
    user = user_or_id
    if isinstance(user_or_id, uuid.UUID):
        from ..models.user import User
        user = db.query(User).filter(User.id == user_or_id).first()
    return sees_internal(db, project_id, user)


def share_comment_visibility(db, project_id: uuid.UUID, user, requested: str) -> str:
    """Visibility of a comment a signed-in user posts through a share link.

    The share route has already refused `internal` from anyone outside the
    internal tier. What is left to decide is the team's own comments, which
    follow the same rule as in the review screen.
    """
    if user is not None and sees_internal(db, project_id, user):
        return comment_visibility_for(db, project_id, user, requested)
    return requested


def activity_filter(db, project_id: uuid.UUID, user) -> tuple:
    """Conditions for a list of `ShareLinkActivity` rows read by `user`: the
    client tier is not shown rows about a hidden asset, which carry its name."""
    if sees_internal(db, project_id, user):
        return ()
    from ..models.share import ShareLinkActivity
    return (or_(ShareLinkActivity.asset_id.is_(None), ShareLinkActivity.asset_id.not_in(_hidden_assets())),)
