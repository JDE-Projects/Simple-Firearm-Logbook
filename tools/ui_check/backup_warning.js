// ui_drive backup-warning scenario. The fixture leaves a repair-failure
// record in place because launch has no backup to check or clear.
export default async function backupWarning(helpers) {
  const { click, evaluate, waitFor, check, screenshot, fixture } = helpers;
  const visible = id => `!document.getElementById('${id}').hidden`;
  const isOpen = id => `document.getElementById('${id}').classList.contains('open')`;

  await waitFor("typeof api === 'function' && api() && typeof api().get_backup_warning === 'function'", 10000);
  check("the fixture planted the repair failure", fixture.ok === true, JSON.stringify(fixture));
  await waitFor(visible("backupWarning"), 10000);
  const warning = await evaluate("api().get_backup_warning()");
  const bar = await evaluate("({message: document.getElementById('backupWarningMessage').textContent, advice: document.getElementById('backupWarningAdvice').textContent})");
  check("the warning bar shows the repair failure and advice",
    bar.message === fixture.message && bar.advice === warning.warning.advice, JSON.stringify(bar));
  await screenshot("warning-bar-dark");

  await click("#backupWarningOpenBackupsBtn");
  await waitFor(isOpen("backupsModalScrim"), 10000);
  await waitFor("document.querySelector('#backupsProblem .bk-problem-line')", 10000);
  const backupText = await evaluate("document.getElementById('backupsProblem').textContent");
  check("Backups lists the repair failure with its advice",
    backupText.includes(fixture.message) && backupText.includes(warning.warning.advice), backupText);
  await screenshot("warning-backups-dark");

  await click("#backupsCloseBtn");

  await click("#menu-settings");
  await click('[data-menu-item="theme-light"]');
  await waitFor("document.body.classList.contains('light')", 5000);
  await screenshot("warning-bar-light");
  await click("#backupWarningOpenBackupsBtn");
  await waitFor(isOpen("backupsModalScrim"), 10000);
  await screenshot("warning-backups-light");

  await click("#backupsCloseBtn");
  await click("#menu-settings");
  await click('[data-menu-item="theme-dark"]');
  await waitFor("!document.body.classList.contains('light')", 5000);
  await click("#backupWarningDismissBtn");
  await waitFor("document.getElementById('backupWarning').hidden", 10000);
  const dismissed = await evaluate("api().get_backup_warning()");
  check("Dismiss hides the warning record", dismissed && dismissed.warning === null, JSON.stringify(dismissed));

  await click("#menu-file");
  await click('[data-menu-item="backup-restore"]');
  await waitFor(isOpen("backupsModalScrim"), 10000);
  await waitFor("document.querySelector('#backupsProblem .bk-problem-line')", 10000);
  const retained = await evaluate("document.getElementById('backupsProblem').textContent");
  check("Backups retains the dismissed repair-failure line", retained.includes(fixture.message), retained);
}
