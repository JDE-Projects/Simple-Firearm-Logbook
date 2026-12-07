// ui_drive backup-warning-push scenario. There is no repair-failure record at
// launch, so calling the page callback must leave the hidden bar unchanged.
export default async function backupWarningPush(helpers) {
  const { evaluate, waitFor, check } = helpers;

  await waitFor("typeof api === 'function' && api() && typeof window.onBackupWarning === 'function'", 10000);
  const before = await evaluate("api().get_backup_warning()");
  await evaluate("window.onBackupWarning(); true");
  await waitFor("document.getElementById('backupWarning').hidden", 10000);
  const after = await evaluate("api().get_backup_warning()");
  check("a warning push with no record keeps the bar hidden",
    before.warning === null && after.warning === null, JSON.stringify({before, after}));
}
