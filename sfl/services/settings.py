"""App-level settings and misc bridge helpers: theme preference, opening a
link in the system browser, and the GitHub update check."""
import json
import re
import urllib.error
import urllib.parse
import urllib.request

from sfl import config
from sfl.debug_log import describe_error
from sfl.errors import _update_error_reason
from sfl.prefs import load_prefs, save_prefs


_THEME_NAME = re.compile(r"[a-z][a-z0-9-]{0,31}")


def set_allowed_themes(themes) -> tuple:
    """Validate and store the themes an embedding app makes available."""
    if isinstance(themes, str):
        raise ValueError("Themes must be an iterable of theme names.")  # noqa: TRY004 - public API requires ValueError.
    try:
        supplied = tuple(themes)
    except TypeError as error:
        raise ValueError("Themes must be an iterable of theme names.") from error
    if any(not isinstance(theme, str) or _THEME_NAME.fullmatch(theme) is None for theme in supplied):
        raise ValueError("Each theme name must use lowercase letters, numbers, or hyphens.")

    allowed = tuple(dict.fromkeys(("dark", *supplied)))
    config.THEMES = allowed
    return allowed


def allowed_themes() -> tuple:
    return config.THEMES


def _load_theme(log=None) -> str:
    theme = load_prefs(log).get("theme")
    return theme if theme in allowed_themes() else "dark"


def get_theme(log=None):
    return _load_theme(log)


def save_theme(log, theme: str):
    if not isinstance(theme, str) or theme not in allowed_themes():
        return {"ok": False}
    prefs = load_prefs(log)
    prefs["theme"] = theme
    if save_prefs(prefs, log):
        log(f"Theme set to {theme}")
        return {"ok": True}
    log("Could not save theme pref")
    return {"ok": False}


def _load_startup_check(log=None) -> bool:
    on = load_prefs(log).get("startup_update_check")
    return on if type(on) is bool else True


def save_startup_check(log, on):
    if type(on) is not bool:
        return {"ok": False, "error": "Startup update check must be on or off."}
    prefs = load_prefs(log)
    prefs["startup_update_check"] = on
    if not save_prefs(prefs, log):
        log("Could not save startup update check setting")
        return {"ok": False, "error": "Couldn't save the setting."}
    log(f"Startup update check set to {'on' if on else 'off'}")
    return {"ok": True, "on": on}


def open_url(log, url):
    """Open a link in the system browser, never by navigating the app window."""
    if not isinstance(url, str):
        log("open_url refused: only https://jde-projects.com links are allowed")
        return {"ok": False}
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        log("open_url refused: only https://jde-projects.com links are allowed")
        return {"ok": False}
    if parts.scheme != "https" or parts.netloc != "jde-projects.com":
        log("open_url refused: only https://jde-projects.com links are allowed")
        return {"ok": False}

    import webbrowser

    webbrowser.open(url)
    return {"ok": True}


def check_update(log):
    """Compare the latest published release to APP_VERSION. Quiet in the UI on
    failure (see _update_error_reason), but always logged when debug is on."""
    result = {"current": config.APP_VERSION, "version": None, "update": False, "offline": False}
    try:
        url = f"https://api.github.com/repos/{config.GITHUB_OWNER}/{config.GITHUB_REPO}/releases/latest"
        req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            data = json.load(r)
        latest = (data.get("tag_name") or "").lstrip("v")
        result["version"] = latest
        if latest and _is_newer(latest, config.APP_VERSION):
            result["update"] = True
        if re.fullmatch(r"\d+(\.\d+){0,3}", latest):
            log(f"check_update: found v{latest}, current v{config.APP_VERSION}")
        else:
            log("check_update: found an unrecognized version tag")
    except Exception as e:
        result["offline"] = True
        result["reason"] = _update_error_reason(e)
        log(f"check_update failed ({describe_error(e)})")
    return result


def _is_newer(latest: str, current: str) -> bool:
    def parts(v):
        out = []
        for p in v.split("."):
            try:
                out.append(int(p))
            except ValueError:
                out.append(0)
        return out

    return parts(latest) > parts(current)
