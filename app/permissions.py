from __future__ import annotations

from dataclasses import dataclass

from app.security import User


@dataclass(frozen=True)
class Grant:
    can_view: bool = False
    can_download: bool = False
    can_submit: bool = False
    can_maintain: bool = False

    def as_dict(self) -> dict:
        return {
            "view": self.can_view,
            "download": self.can_download,
            "submit": self.can_submit,
            "maintain": self.can_maintain,
        }


@dataclass(frozen=True)
class Space:
    id: int
    name: str
    kind: str


def grant_from_row(row) -> Grant | None:
    if row is None:
        return None
    return Grant(
        can_view=bool(row["can_view"]),
        can_download=bool(row["can_download"]),
        can_submit=bool(row["can_submit"]),
        can_maintain=bool(row["can_maintain"]),
    )


def space_of(row) -> Space:
    """Build a Space from a joined item/version row or a spaces row."""
    if "space_kind" in row.keys():
        return Space(id=row["space_id"], name=row["space_name"], kind=row["space_kind"])
    return Space(id=row["id"], name=row["name"], kind=row["kind"])


def can_view_space(user: User, space: Space, grant: Grant | None) -> bool:
    """Published discovery: admin, every active employee for training, or an explicit view grant."""
    if not user.is_active:
        return False
    if user.is_admin:
        return True
    if space.kind == "training":
        return True
    return bool(grant and grant.can_view)


def can_download_space(user: User, space: Space, grant: Grant | None) -> bool:
    """Download is never implied by admin, training membership, or view."""
    if not user.is_active:
        return False
    if not (grant and grant.can_download):
        return False
    return can_view_space(user, space, grant)


def can_submit(user: User, grant: Grant | None) -> bool:
    return bool(user.is_active and grant and grant.can_submit)


def can_maintain(user: User, grant: Grant | None) -> bool:
    return bool(user.is_active and grant and grant.can_maintain)


def can_approve(user: User, grant: Grant | None, submitter_id: int) -> bool:
    if not user.is_active or user.id == submitter_id:
        return False
    return can_maintain(user, grant)


def can_read_version(user: User, space: Space, grant: Grant | None, version, *, is_current_published: bool) -> bool:
    """Who may see this version's metadata and preview.

    Ordinary employees only see the current published version in a space they can view.
    Account admins can read unpublished and historical versions, but that does not grant download.
    Maintainers can read versions in their space. Submitters can read their own pending and rejected versions.
    """
    if not user.is_active:
        return False
    status = version["status"]
    own = version["submitter_id"] == user.id
    if status == "published" and is_current_published:
        if can_view_space(user, space, grant):
            return True
        return own
    if user.is_admin or can_maintain(user, grant):
        return True
    if own and status in {"pending", "rejected"}:
        return True
    return False


def can_download_version(user: User, space: Space, grant: Grant | None, version, *, is_current_published: bool) -> bool:
    """Original-file download. Preview never satisfies this check.

    Current published originals require a download grant.
    Historical originals require a download grant plus maintainer or admin.
    Unpublished, pending, and rejected versions are not served from the download endpoint.
    """
    if not can_download_space(user, space, grant):
        return False
    status = version["status"]
    if status == "published" and is_current_published:
        return True
    if status == "historical" and (user.is_admin or can_maintain(user, grant)):
        return True
    return False


def can_query_audit(user: User) -> bool:
    return bool(user.is_active and user.is_admin)
