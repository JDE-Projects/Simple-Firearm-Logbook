// ui_drive backup-warning-dismiss-fail scenario. The fixture holds preferences
// open, so Dismiss cannot atomically save the dismissed flag.
export default async function backupWarningDismissFail(helpers) {
  const { click, evaluate, waitFor, check, fixture } = helpers;
  const error = "Couldn't hide this warning. It will show again next time the app opens.";

  await waitFor("typeof api === 'function' && api() && typeof api().get_backup_warning === 'function'", 10000);
  check("the fixture holds preferences open", fixture.ok === true && fixture.pref_held === true, JSON.stringify(fixture));
  await waitFor("!document.getElementById('backupWarning').hidden", 10000);
  await click("#backupWarningDismissBtn");
  await waitFor(`!document.getElementById('backupWarning').hidden && document.getElementById('toast').textContent === ${JSON.stringify(error)}`, 10000);
  const state = await evaluate("({visible: !document.getElementById('backupWarning').hidden, toast: document.getElementById('toast').textContent})");
  check("a failed dismiss keeps the bar and shows the save error", state.visible && state.toast === error, JSON.stringify(state));
}
