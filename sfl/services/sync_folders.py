"""Find whether folders are within known cloud-sync locations."""

import json
import os

try:
    import winreg
except ImportError:  # not Windows
    winreg = None

ONEDRIVE_ACCOUNTS_KEY = r"Software\Microsoft\OneDrive\Accounts"
GOOGLE_DRIVE_VOLUME_LABEL = "Google Drive"


def _volume_label(drive_root):
    """Return the volume label of a drive such as ``G:\\``, or None.

    Read-only. Any failure, or a platform without the Windows call, gives
    None, so the drive is not treated as Google Drive.
    """
    try:
        import ctypes

        buffer = ctypes.create_unicode_buffer(261)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(
            ctypes.c_wchar_p(drive_root), buffer, len(buffer), None, None, None, None, 0
        )
    except (AttributeError, OSError, ValueError):
        return None
    return buffer.value if ok else None


def candidate_drive_roots(paths):
    """Return the checked folders' drives that are Google Drive's own drive.

    Google Drive's streaming setup shows the user's files on a drive of its
    own, labelled "Google Drive". Everything on that drive is synced, and
    the folder names on it ("My Drive", "Shared drives") follow the Windows
    language, so the whole drive counts. A drive counts only when its label
    matches, so an ordinary ``D:\\My Drive`` is not taken for Google Drive.
    Network shares (``\\\\server\\share``) never count. The label is the name
    Google Drive is reported to give its drive, not one Google documents; a
    differently labelled Google Drive drive is not detected.

    Only the drives of the checked folders are probed: a folder can only sit
    on its own drive, and probing every drive letter can stall on a
    disconnected network drive.
    """
    roots = []
    for path in paths:
        if path is None:
            continue
        drive = os.path.splitdrive(os.path.abspath(path))[0]
        if not drive or drive.startswith(("\\\\", "//")):
            continue
        drive_root = drive + os.sep
        label = _volume_label(drive_root)
        if isinstance(label, str) and label.casefold() == GOOGLE_DRIVE_VOLUME_LABEL.casefold():
            roots.append(drive_root)
    return roots


def _existing_roots(roots):
    return [root for root in roots if isinstance(root, str) and root and os.path.isdir(root)]


def _onedrive_registry_roots():
    """Return the folders of OneDrive's signed-in accounts, read-only.

    OneDrive lists each signed-in account as a subkey of its Accounts key
    (Personal, Business1, ...) with the account's folder in the UserFolder
    value. This finds OneDrive when the app starts without OneDrive's
    environment variables. A missing key or value means no folder.
    """
    if winreg is None:
        return []
    roots = []
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, ONEDRIVE_ACCOUNTS_KEY) as accounts:
            index = 0
            while True:
                try:
                    name = winreg.EnumKey(accounts, index)
                except OSError:
                    break
                index += 1
                try:
                    with winreg.OpenKey(accounts, name) as account:
                        value, _kind = winreg.QueryValueEx(account, "UserFolder")
                except OSError:
                    continue
                if isinstance(value, str):
                    roots.append(value)
    except OSError:
        pass
    return roots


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
    roots.extend(_onedrive_registry_roots())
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
