// ui_drive theme-save-fail scenario for Simple Firearm Logbook. The fixture
// holds the settings file open so saving it fails. Choosing a Settings item
// must show an error and leave the theme as it was, so the screen never shows
// a theme that will be lost at the next launch.

export default async function themeSaveFail(helpers) {
  const { evaluate, waitFor, click, check, screenshot } = helpers;

  await waitFor("typeof api === 'function' && api() && typeof api().save_theme === 'function'", 10000);
  // Start-up fills in the header and applies the theme, so wait for it to finish.
  await waitFor("STATE.startupCheck !== 'pending'", 10000);
  const before = await evaluate("document.body.classList.contains('light')");
  check("the app starts in the dark theme", before === false, `light=${before}`);

  await click("#menu-settings");
  await click('[data-menu-item="theme-light"]');
  let shown = true;
  await waitFor(
    "document.getElementById('toast').style.display === 'block'" +
    " && document.getElementById('toast').textContent.includes('Could not save the theme')",
    5000,
  ).catch(() => { shown = false; });
  const text = await evaluate("document.getElementById('toast').textContent");
  check("a failed theme save shows an error", shown, text);

  const after = await evaluate("document.body.classList.contains('light')");
  check("the theme stays as it was when the save fails", after === false, `light=${after}`);

  await click("#menu-settings");
  await click('[data-menu-item="startup-check"]');
  let startupShown = true;
  await waitFor(
    "document.getElementById('toast').style.display === 'block'" +
    " && document.getElementById('toast').textContent.includes(\"Couldn't save the setting\")",
    5000,
  ).catch(() => { startupShown = false; });
  await click("#menu-settings");
  const startupChecked = await evaluate("document.querySelector('[data-menu-item=\"startup-check\"]').getAttribute('aria-checked')");
  check("a failed startup-check save shows an error and stays checked", startupShown && startupChecked === "true", startupChecked);
  await screenshot("theme-save-fail", 0);
}
