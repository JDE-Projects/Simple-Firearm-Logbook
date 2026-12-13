"""Find whether folders are within known cloud-sync locations."""

import json
import os


def candidate_drive_roots(paths):
    """Return the Google Drive root a checked folder's own drive could hold.

    Only the drives of the checked folders are probed: a folder can only sit
    inside "My Drive" on its own drive, and probing every drive letter can
    stall on a disconnected network drive.
    """
    roots = []
    for path in paths:
        if path is None:
            continue
        drive = os.path.splitdrive(os.path.abspath(path))[0]
        if drive:
            roots.append(os.path.join(drive + os.sep, "My Drive"))
    return roots


def _existing_roots(roots):
    return [root for root in roots if isinstance(root, str) and root and os.path.isdir(root)]


def _dropbox_roots(env):
    roots = []
    for variable in ("APPDATA", "LOCALAPPDATA"):
        parent = env.get(variable)
        if not parent:
            continue
        try:
            with open(os.path.join(parent, "Dropbox", "info.json"), encoding="utf-8") as handle:
                accounts = json.load(handle)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError, ValueError):
            continue
        if not isinstance(accounts, dict):
            continue
        for account in accounts.values():
            if isinstance(account, dict) and isinstance(account.get("path"), str):
                roots.append(account["path"])
    return roots


def _is_inside(path, root):
    path = os.path.normcase(os.path.abspath(path))
    root = os.path.normcase(os.path.abspath(root))
    try:
        return os.path.commonpath((path, root)) == root
    except ValueError:
        return False


def in_known_sync_folder(paths, env=None):
    """Return whether any folder in ``paths`` is within a known sync root."""
    env = os.environ if env is None else env
    roots = [env.get(name) for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")]
    roots.extend(_dropbox_roots(env))
    user_profile = env.get("USERPROFILE")
    if user_profile:
        roots.extend((os.path.join(user_profile, "Google Drive"), os.path.join(user_profile, "My Drive")))
    roots.extend(candidate_drive_roots(paths))
    roots = _existing_roots(roots)
    for path in paths:
        if path is not None and any(_is_inside(path, root) for root in roots):
            return True
    return False
