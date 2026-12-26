"""Photo storage: add (from a file picker or raw drag-and-drop bytes),
delete, set primary, and read back as base64 for in-app display or export
embedding."""
import base64
import io
import os

import webview

from sfl import config, paths
from sfl.debug_log import describe_error
from sfl.images import (
    _photo_b64_too_large,
    _photo_bytes_too_large,
    _photo_source_too_large,
    _sniff_image_mime,
    optimize_image_to_jpeg,
    photo_failure_warning,
)
from sfl import storage
from sfl.db import connection_lock, resolve_connection
from sfl.safe_save import replace_when_complete

IMAGE_FILE_TYPES = ("Image Files (*.jpg;*.jpeg;*.png;*.bmp;*.gif;*.webp;*.tif;*.tiff)",)


def _get_photos(conn, firearm_id) -> list:
    rows = conn.execute(
        "SELECT id, filename, seq, is_primary FROM photos WHERE firearm_id=? ORDER BY seq",
        (firearm_id,),
    ).fetchall()
    return [
        {"id": r["id"], "filename": r["filename"], "seq": r["seq"], "is_primary": bool(r["is_primary"])}
        for r in rows
    ]


def _photo_data_uri(p: dict) -> str | None:
    full = paths._safe_photo_path(p["filename"])
    if not full or not os.path.isfile(full):
        return None
    try:
        data = storage.current().read_bytes(full)
        mime = _sniff_image_mime(data)
        b64 = base64.b64encode(data).decode("ascii")
        return f"data:{mime};base64,{b64}"
    except Exception:
        return None


def _photo_with_data(p: dict) -> dict:
    return {**p, "data_uri": _photo_data_uri(p)}


def _import_photo_sources(firearm_id, row, cur, seq, has_primary, sources, written_paths, log):
    """Shared photo import loop, used by both add_photos (a file path per
    source) and add_photos_from_data (raw bytes per source), so the naming
    scheme, sequence numbering, and failure handling never drift between
    the two entry points.

    Each item in `sources` is a dict:
      - "opener": what optimize_image_to_jpeg can open (a path or a
        file-like object), or None if the source already failed before
        reaching that step (bad extension, undecodable data, etc.);
      - "too_large": True if the source has already been measured and is
        over MAX_IMAGE_BYTES, so it must be refused before it is opened;
      - "label": the source's name, never written to the log;
      - "skip_reason": only used when "opener" is None, a short phrase
        describing why for the log line.

    Creates photos\\ if needed, inserts one row per successfully imported
    source under the {lognum}_{seq}.jpg naming scheme, and makes the first
    photo added primary if the firearm has none yet. A source that fails
    never burns a sequence number. Does not commit: the caller commits
    once after this returns. Returns (added, failed, seq, has_primary,
    fail_counts), where fail_counts is a {"not_image": n, "damaged": n,
    "too_large": n, "missing": n} dict tallying why each refused source
    failed.

    `written_paths` is a list the caller owns: each file this call
    successfully writes to disk is appended to it, so the caller can
    remove them if a later step (the commit) fails.
    """
    photos_dir = os.path.join(paths.app_dir(), config.PHOTOS_DIRNAME)
    os.makedirs(photos_dir, exist_ok=True)

    added = 0
    failed = 0
    fail_counts = {"not_image": 0, "damaged": 0, "too_large": 0, "missing": 0}
    for source in sources:
        if source.get("opener") is None:
            # Already failed before reaching the optimize step: never
            # burns a sequence number.
            failed += 1
            fail_counts[source.get("category", "damaged")] += 1
            log(f"Photo skipped, {source.get('skip_reason', 'unreadable')}")
            continue
        if source.get("too_large"):
            # Refuse to even open it: never burns a sequence number.
            failed += 1
            fail_counts["too_large"] += 1
            log("Photo skipped, over the size limit")
            continue
        seq += 1
        target_name = f"{row['log_number']}_{seq}.jpg"
        target_full = os.path.join(photos_dir, target_name)
        try:
            storage.current().write_bytes(target_full, optimize_image_to_jpeg(source["opener"]))
        except Exception as e:
            # Never store a broken or half-written photo, and don't burn
            # a sequence number on one that didn't make it in.
            seq -= 1
            failed += 1
            fail_counts["damaged"] += 1
            log(f"Photo optimize failed ({describe_error(e)})")
            try:
                if os.path.exists(target_full):
                    storage.current().remove(target_full)
            except Exception:
                pass
            continue
        written_paths.append(target_full)
        rel_name = f"{config.PHOTOS_DIRNAME}/{target_name}"
        is_primary = 1 if not has_primary else 0
        cur.execute(
            "INSERT INTO photos (firearm_id, filename, seq, is_primary) VALUES (?, ?, ?, ?)",
            (firearm_id, rel_name, seq, is_primary),
        )
        if is_primary:
            has_primary = True
        added += 1
    return added, failed, seq, has_primary, fail_counts


def _photo_import_result(conn, firearm_id, added, fail_counts):
    result = {"ok": True, "photos": _get_photos(conn, firearm_id), "added": added}
    # No silent failures: tell the user some photos didn't make it.
    warning = photo_failure_warning(fail_counts)
    if warning:
        result["warning"] = warning
    return result


def pick_photos(window, log):
    """Open the native photo picker and return its selection, if any."""
    return window.create_file_dialog(
        webview.FileDialog.OPEN, allow_multiple=True, file_types=IMAGE_FILE_TYPES,
    )


def import_picked_photos(conn, log, firearm_id, picked):
    """Import paths returned by :func:`pick_photos` into a firearm."""
    from sfl.services.firearms import _get_firearm_row

    written_paths = []
    try:
        row = _get_firearm_row(conn, firearm_id)
        if row is None:
            return {"ok": False, "error": "That firearm no longer exists."}
        source_paths = list(picked) if isinstance(picked, (list, tuple)) else [picked]

        cur = conn.cursor()
        seq = cur.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM photos WHERE firearm_id=?", (firearm_id,)
        ).fetchone()[0]
        has_primary = cur.execute(
            "SELECT COUNT(*) FROM photos WHERE firearm_id=? AND is_primary=1", (firearm_id,)
        ).fetchone()[0] > 0

        # A chosen file that is gone by the time it is read (moved or
        # deleted after picking), or that has an unsupported extension, is
        # refused and counted, so the warning names it instead of the
        # import reporting success with nothing added.
        sources = []
        for src in source_paths:
            if not src:
                continue
            if not os.path.isfile(src):
                sources.append({
                    "opener": None, "label": src, "category": "missing",
                    "skip_reason": "file not found",
                })
                continue
            ext = os.path.splitext(src)[1].lower()
            if ext not in config.IMAGE_EXTENSIONS:
                sources.append({
                    "opener": None, "label": src, "category": "not_image",
                    "skip_reason": "not a supported image type",
                })
                continue
            sources.append({
                "opener": src,
                "too_large": _photo_source_too_large(src),
                "label": src,
            })

        added, failed, seq, has_primary, fail_counts = _import_photo_sources(
            firearm_id, row, cur, seq, has_primary, sources, written_paths, log
        )
        storage.current().commit(conn)
        log(f"Added {added} photo(s) to firearm {row['log_number']}"
            + (f", {failed} failed" if failed else ""))
        return _photo_import_result(conn, firearm_id, added, fail_counts)
    except Exception as e:
        conn.rollback()
        for p in written_paths:
            try:
                storage.current().remove(p)
            except Exception:
                pass
        log(f"add_photos failed ({describe_error(e)})")
        return {"ok": False, "error": "Couldn't add the photo(s)."}


def add_photos(conn, window, log, firearm_id):
    """Pick photos, then import them for a firearm."""
    picked = pick_photos(window, log)
    if not picked:
        return {"ok": True, "cancelled": True}
    return import_picked_photos(conn, log, firearm_id, picked)


def add_photos_from_data(conn, log, firearm_id, files):
    """Imports photos from raw bytes instead of a file path, for a
    browser drag-and-drop drop of image data. `files` is a list of
    {"name": <original filename>, "data": <base64-encoded contents>}
    dicts. Shares the naming scheme, sequence numbering, and
    first-photo-becomes-primary rule with add_photos via
    _import_photo_sources, so nothing can drift between the two."""
    from sfl.services.firearms import _get_firearm_row

    written_paths = []
    try:
        row = _get_firearm_row(conn, firearm_id)
        if row is None:
            return {"ok": False, "error": "That firearm no longer exists."}

        cur = conn.cursor()
        seq = cur.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM photos WHERE firearm_id=?", (firearm_id,)
        ).fetchone()[0]
        has_primary = cur.execute(
            "SELECT COUNT(*) FROM photos WHERE firearm_id=? AND is_primary=1", (firearm_id,)
        ).fetchone()[0] > 0

        sources = []
        for f in files or []:
            f = f or {}
            name = f.get("name") or ""
            label = name or "(unnamed)"
            ext = os.path.splitext(name)[1].lower()
            if ext not in config.IMAGE_EXTENSIONS:
                sources.append({
                    "opener": None, "label": label, "category": "not_image",
                    "skip_reason": "not a supported image type",
                })
                continue
            raw = f.get("data")
            if not raw:
                sources.append({
                    "opener": None, "label": label, "category": "damaged",
                    "skip_reason": "no data received",
                })
                continue
            if _photo_b64_too_large(raw):
                # Refuse from the encoded length alone, before spending
                # the memory to base64-decode an oversized payload.
                sources.append({
                    "opener": label, "too_large": True, "label": label,
                })
                continue
            try:
                data = base64.b64decode(raw, validate=True)
            except Exception:
                sources.append({
                    "opener": None, "label": label, "category": "damaged",
                    "skip_reason": "couldn't decode",
                })
                continue
            sources.append({
                "opener": io.BytesIO(data),
                "too_large": _photo_bytes_too_large(data),
                "label": label,
            })

        added, failed, seq, has_primary, fail_counts = _import_photo_sources(
            firearm_id, row, cur, seq, has_primary, sources, written_paths, log
        )
        storage.current().commit(conn)
        log(f"Added {added} photo(s) to firearm {row['log_number']}"
            + (f", {failed} failed" if failed else ""))
        return _photo_import_result(conn, firearm_id, added, fail_counts)
    except Exception as e:
        conn.rollback()
        for p in written_paths:
            try:
                storage.current().remove(p)
            except Exception:
                pass
        log(f"add_photos_from_data failed ({describe_error(e)})")
        return {"ok": False, "error": "Couldn't add the photo(s)."}


def delete_photo(conn, log, photo_id):
    try:
        row = conn.execute("SELECT * FROM photos WHERE id=?", (photo_id,)).fetchone()
        if row is None:
            return {"ok": False, "error": "That photo no longer exists."}
        firearm_id = row["firearm_id"]
        was_primary = bool(row["is_primary"])
        full = paths._safe_photo_path(row["filename"])
        cur = conn.cursor()
        cur.execute("DELETE FROM photos WHERE id=?", (photo_id,))
        if was_primary:
            nxt = cur.execute(
                "SELECT id FROM photos WHERE firearm_id=? ORDER BY seq LIMIT 1", (firearm_id,)
            ).fetchone()
            if nxt:
                cur.execute("UPDATE photos SET is_primary=1 WHERE id=?", (nxt["id"],))
        storage.current().commit(conn)
        warning = None
        if full:
            try:
                storage.current().remove(full)
            except Exception as e:
                log(f"Deleted photo {photo_id}, but couldn't remove its file ({describe_error(e)})")
                warning = (
                    "The photo was deleted, but its file could not be removed from disk. "
                    "See the log for details."
                )
        log(f"Deleted photo {photo_id}")
        result = {"ok": True, "photos": _get_photos(conn, firearm_id)}
        if warning:
            result["warning"] = warning
        return result
    except Exception as e:
        conn.rollback()
        log(f"delete_photo failed ({describe_error(e)})")
        return {"ok": False, "error": "Couldn't delete the photo."}


def set_primary_photo(conn, log, photo_id):
    try:
        row = conn.execute("SELECT * FROM photos WHERE id=?", (photo_id,)).fetchone()
        if row is None:
            return {"ok": False, "error": "That photo no longer exists."}
        firearm_id = row["firearm_id"]
        cur = conn.cursor()
        cur.execute("UPDATE photos SET is_primary=0 WHERE firearm_id=?", (firearm_id,))
        cur.execute("UPDATE photos SET is_primary=1 WHERE id=?", (photo_id,))
        storage.current().commit(conn)
        log(f"Primary photo set for firearm {firearm_id}")
        return {"ok": True, "photos": _get_photos(conn, firearm_id)}
    except Exception as e:
        conn.rollback()
        log(f"set_primary_photo failed ({describe_error(e)})")
        return {"ok": False, "error": "Couldn't set the primary photo."}


def get_photo_data(log, filename):
    """Returns a photo's bytes as a base64 data URI for in-app display.
    Images are stored next to the exe (not bundled), so this is the one
    reliable way to show them from a UI file that may itself be running
    out of a PyInstaller temp folder."""
    try:
        full = paths._safe_photo_path(filename)
        if not full or not os.path.isfile(full):
            return {"ok": False, "error": "That photo file is missing."}
        data = storage.current().read_bytes(full)
        mime = _sniff_image_mime(data)
        b64 = base64.b64encode(data).decode("ascii")
        return {"ok": True, "data_uri": f"data:{mime};base64,{b64}"}
    except Exception as e:
        log(f"get_photo_data failed ({describe_error(e)})")
        return {"ok": False, "error": "Couldn't load that photo."}


def save_photo_copy(conn, window, log, photo_id):
    """Copy a stored photo to a location selected by the user."""
    try:
        with connection_lock():
            conn = resolve_connection(conn)
            row = conn.execute(
                "SELECT photos.*, firearms.log_number FROM photos "
                "JOIN firearms ON firearms.id=photos.firearm_id WHERE photos.id=?",
                (photo_id,),
            ).fetchone()
            if row is None:
                return {"ok": False, "error": "That photo no longer exists."}
            full = paths._safe_photo_path(row["filename"])
            if full is None or not os.path.isfile(full):
                return {"ok": False, "missing": True, "error": "That photo file is missing."}
            photos = _get_photos(conn, row["firearm_id"])
            position = next(i for i, photo in enumerate(photos, start=1) if photo["id"] == photo_id)
            ext = os.path.splitext(row["filename"])[1]
            default_name = paths.sanitize_filename(f"SFL-{row['log_number']}_{position:02d}{ext}")
        dialog_kwargs = {
            "save_filename": default_name,
            "file_types": ("JPEG Images (*.jpg;*.jpeg)",),
        }
        directory = paths.downloads_dir()
        if directory:
            dialog_kwargs["directory"] = directory
        result = window.create_file_dialog(webview.FileDialog.SAVE, **dialog_kwargs)
        if not result:
            return {"ok": True, "cancelled": True}
        path = result[0] if isinstance(result, (list, tuple)) else result
        if not path:
            return {"ok": True, "cancelled": True}
        if ext and not os.path.splitext(path)[1]:
            path += ext
        if paths.is_stored_file(path):
            return {"ok": False, "error": paths.STORED_FILE_ERROR}
        with replace_when_complete(path, log) as temporary:
            storage.current().export_file(full, temporary)
        log(f"Saved a copy of photo {photo_id}")
        return {"ok": True, "path": path}
    except Exception as e:
        log(f"save_photo_copy failed ({describe_error(e)})")
        return {"ok": False, "error": "Couldn't save a copy of the photo."}
