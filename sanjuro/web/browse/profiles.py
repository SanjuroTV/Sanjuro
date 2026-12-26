"""Who's watching?, and managing profiles (`auth/profiles.py`).

Everyone signed in picks between their account's profiles; nothing else is reachable until they do
(`sanjuro._require_profile`). Adding, editing and deleting a profile takes `profile.manage` for your own account's;
admins (superusers) change anyone's, from Library → Users, through the same forms. Pictures are served to the
account's own sessions and to admins.

Reads: an account's profiles are a range of `ix_profiles_account` (at most five); a profile is a primary-key seek.
"""

from flask import abort, current_app, flash, g, redirect, render_template, request, send_file, url_for

from ...auth import avatars, sessions
from ...auth import profiles as profile_rules
from ...auth.avatars import PictureError
from ...auth.permissions import can, deny
from ...auth.profiles import ProfileError
from ...db import get_db, write_transaction
from ...library import art
from ...models import Profile
from ..common import browse_bp
from ..util import local_next, safe_next


def _signed_in():
    return g.principal.is_authenticated


def may_manage(account_id):
    """Whether this request may add, change or delete the profiles of this account."""
    if not _signed_in():
        return False
    if g.principal.is_superuser:
        return True
    return account_id == g.user.id and can(g.principal, "profile.manage")


def _page(manage, *, status=200, dialog=None, errors=None, form=None):
    db = get_db()
    shown = profile_rules.of_account(db, g.user.id)
    editing = None
    if dialog and dialog[0] == "add" and len(shown) >= profile_rules.MAX:
        dialog = None  # no Add profile to show it in: the error goes on the page
    if dialog and dialog[0] in ("edit", "delete"):
        editing = next((p for p in shown if p.id == dialog[1]), None)
        if editing is None:
            dialog = None
    # The edit dialogs are on the page whenever they can be opened, including the picker, so selecting
    # Manage profiles doesn't fetch them again. Their playlist counts are one grouped read.
    can_manage = may_manage(g.user.id)
    return render_template(
        "browse/profiles.html",
        profiles=shown,
        manage=manage,
        can_manage=can_manage,
        can_add=can_manage and len(shown) < profile_rules.MAX,
        dialog=dialog[0] if dialog else None,
        editing=editing,
        owned=profile_rules.owned_counts(db, [p.id for p in shown]) if can_manage else {},
        palette=profile_rules.PALETTE,
        next_color=profile_rules.next_color({p.color for p in shown}),
        errors=errors or [],
        form=form,
        next=safe_next(request.args.get("next")) or "",
    ), status


@browse_bp.get("/profiles")
def profiles():
    """Who's watching?, or Select Profile when this device already has one. Tiles switch profile."""
    if not _signed_in():
        return deny()
    return _page(False)


@browse_bp.get("/profiles/manage")
def manage_profiles():
    """The same screen with Manage profiles selected: a pencil on each picture, and a tile opens its edit dialog.
    `?edit=<id>`, `?add=1` and `?delete=<id>` open one without script."""
    if not _signed_in():
        return deny()
    if not may_manage(g.user.id):
        return redirect(url_for("browse.profiles"))
    dialog = None
    if request.args.get("add"):
        dialog = ("add", None)
    elif request.args.get("edit", "").isdigit():
        dialog = ("edit", int(request.args["edit"]))
    elif request.args.get("delete", "").isdigit():
        dialog = ("delete", int(request.args["delete"]))
    return _page(True, dialog=dialog)


@browse_bp.post("/profiles/<int:profile_id>/pick")
def pick_profile(profile_id):
    """Watch as this profile on this device. Only the account's own profiles, admins included."""
    if not _signed_in():
        return deny()
    db = get_db()
    profile = db.get(Profile, profile_id)
    if profile is None or profile.account_id != g.user.id:
        abort(404)
    db.rollback()
    with write_transaction() as writing:
        sessions.choose_profile(writing, sessions.token_hash(g.auth_token), profile_id)
    return redirect(safe_next(request.form.get("next")) or url_for("browse.home"))


def _account_of_form():
    """The account a new profile is for: yours, or for admins, the one the form names (Library → Users)."""
    raw = request.form.get("account", "")
    if raw.isdigit() and g.principal.is_superuser:
        return int(raw)
    return g.user.id


def _picture_upload():
    """The uploaded picture's bytes, or None when none was chosen. PictureError when it's too big."""
    upload = request.files.get("picture")
    if upload is None or not upload.filename:
        return None
    data = upload.stream.read(avatars.MAX_BYTES + 1)
    if len(data) > avatars.MAX_BYTES:
        raise PictureError(avatars.NOT_A_PICTURE)
    return data


def _back(fallback):
    return redirect(local_next(fallback))


def _failed(kind, profile_id, error):
    """A form that didn't go through: back to the dialog it came from, with the error inside and what was typed
    kept. From Library → Users it's a message on that page instead."""
    back = safe_next(request.form.get("next"))
    if back and not back.startswith(url_for("browse.manage_profiles")) and not back.startswith(url_for("browse.profiles")):
        flash(str(error))
        return redirect(back)
    return _page(True, status=400, dialog=(kind, profile_id), errors=[str(error)], form=request.form)


@browse_bp.post("/profiles/new")
def add_profile():
    if not _signed_in():
        return deny()
    account_id = _account_of_form()
    if not may_manage(account_id):
        return deny()
    data_dir = current_app.config["DATA_DIR"]
    get_db().rollback()
    try:
        upload = _picture_upload()
        with write_transaction() as writing:
            profile = profile_rules.create(writing, account_id, request.form.get("name"), request.form.get("color"))
            if upload is not None:
                profile.picture = avatars.save(data_dir, profile.id, upload)
    except (ProfileError, PictureError) as error:
        return _failed("add", None, error)
    flash(f"Added {profile.name}.")
    return _back(url_for("browse.manage_profiles"))


def _managed(db, profile_id):
    profile = db.get(Profile, profile_id)
    if profile is None or not may_manage(profile.account_id):
        abort(404)
    return profile


@browse_bp.post("/profiles/<int:profile_id>")
def edit_profile(profile_id):
    """Rename, recolor, and set or remove the picture."""
    if not _signed_in():
        return deny()
    _managed(get_db(), profile_id)
    data_dir = current_app.config["DATA_DIR"]
    get_db().rollback()
    old = new = None
    try:
        upload = _picture_upload()
        with write_transaction() as writing:
            profile = _managed(writing, profile_id)
            profile_rules.rename(writing, profile, request.form.get("name"), request.form.get("color"))
            if upload is not None:
                old, new = profile.picture, avatars.save(data_dir, profile.id, upload)
                profile.picture = new
            elif request.form.get("remove_picture"):
                old, profile.picture = profile.picture, None
            name = profile.name
    except (ProfileError, PictureError) as error:
        if new is not None:
            avatars.remove(data_dir, new)
        return _failed("edit", profile_id, error)
    if old:
        avatars.remove(data_dir, old)
    flash(f"Saved {name}.")
    return _back(url_for("browse.manage_profiles"))


@browse_bp.post("/profiles/<int:profile_id>/delete")
def delete_profile(profile_id):
    """Delete a profile with its history, resume points, My List and playlists. An account keeps one."""
    if not _signed_in():
        return deny()
    data_dir = current_app.config["DATA_DIR"]
    get_db().rollback()
    with write_transaction() as writing:
        profile = _managed(writing, profile_id)
        if not profile_rules.deletable(writing, profile):
            flash("An account keeps at least one profile.")
            return _back(url_for("browse.manage_profiles"))
        name, picture = profile.name, profile.picture
        collections = profile_rules.collection_ids(writing, [profile.id])
        # Its playlists, My List, history and resume points go with it (ON DELETE CASCADE); devices watching as it
        # go back to Who's watching? (SET NULL).
        writing.delete(profile)
    if picture:
        avatars.remove(data_dir, picture)
    for collection_id in collections:
        art.remove_owner(data_dir, "collection", collection_id)
    flash(f"Deleted {name}.")
    return _back(url_for("browse.manage_profiles"))


@browse_bp.get("/profiles/<int:profile_id>/picture/<name>")
def profile_picture(profile_id, name):
    """A profile's picture, for its account's sessions and admins. Its name changes with each upload, so it's
    cached for good."""
    if not _signed_in():
        abort(404)
    profile = get_db().get(Profile, profile_id)
    if profile is None or profile.picture != name or not (profile.account_id == g.user.id or g.principal.is_superuser):
        abort(404)
    path = avatars.path_for(current_app.config["DATA_DIR"], name, profile_id)
    if path is None or not path.is_file():
        abort(404)
    response = send_file(path, mimetype="image/jpeg", max_age=60 * 60 * 24 * 365)
    response.headers["Cache-Control"] = "private, max-age=31536000, immutable"
    return response
