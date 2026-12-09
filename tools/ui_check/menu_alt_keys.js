// ui_drive menu-alt-keys scenario for Simple Firearm Logbook. The fixture
// presses real Alt+S and Alt+F through Windows' own keyboard input, so the
// keys pass through Qt as a person's would. This page script signals each
// step by saving the startup update check setting (off, then on), and checks
// that the matching menu opened with its first item focused. If a menu does
// not open, menu_alt_keys.txt in the run folder says whether the key was sent.

export default async function menuAltKeys(helpers) {
  const { evaluate, waitFor, check, screenshot } = helpers;
  const opened = (key, firstItem) =>
    waitFor(`document.getElementById('menu-dropdown-${key}').classList.contains('open')` +
      ` && document.activeElement && document.activeElement.dataset.menuItem === '${firstItem}'`, 10000)
      .then(() => true, () => false);

  await waitFor("typeof api === 'function' && api() && STATE.startupCheck !== 'pending'", 15000);

  const off = await evaluate("api().save_startup_check(false)");
  check("the page signalled the Alt+S step", off && off.ok === true, JSON.stringify(off));
  const settingsOpened = await opened("settings", "theme-dark");
  check("a real Alt+S opens Settings with its first item focused", settingsOpened, "");
  // The item Alt+S lands on must be shaded, even though the browser does not
  // count Alt+S as keyboard use for its own focus styling.
  const shading = await evaluate("getComputedStyle(document.activeElement).backgroundColor");
  check("the first Settings item is shaded after Alt+S",
    !/^rgba\(\d+, \d+, \d+, 0\)$|^transparent$/.test(shading), shading);
  if (settingsOpened) await screenshot("alt-s-settings");
  await evaluate("closeMenus(); true");

  const on = await evaluate("api().save_startup_check(true)");
  check("the page signalled the Alt+F step", on && on.ok === true, JSON.stringify(on));
  check("a real Alt+F opens File with its first item focused", await opened("file", "backup-restore"), "");
  await evaluate("closeMenus(); true");
}
