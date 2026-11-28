// ui_drive startup-check-off scenario for Simple Firearm Logbook. The fixture
// disables the quiet startup update check before the app starts.

export default async function startupCheckOff(helpers) {
  const { evaluate, waitFor, click, check } = helpers;

  await waitFor("typeof api === 'function' && api() && STATE.startupCheck !== 'pending'", 10000);
  check("the disabled startup update check was skipped", await evaluate("STATE.startupCheck === 'skipped'"), await evaluate("STATE.startupCheck"));
  await click("#menu-settings");
  check("Settings shows startup update checks disabled", await evaluate("document.querySelector('[data-menu-item=\"startup-check\"]').getAttribute('aria-checked') === 'false'"), "");
}
