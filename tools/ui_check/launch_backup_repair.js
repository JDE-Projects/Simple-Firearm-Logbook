// ui_drive launch-repair scenario. The fixture damages the only automatic
// backup; the launch check must replace it in the background and leave no
// problem behind.
export default async function launchBackupRepair(helpers) {
  const { click, evaluate, waitFor, check, screenshot, fixture } = helpers;

  await waitFor("typeof api === 'function' && api() && typeof api().get_backups_summary === 'function'", 10000);
  check("the fixture planted a damaged backup", fixture.ok === true, JSON.stringify(fixture));

  // Poll until a second backup appears (the replacement) and the cover is down.
  await waitFor("(window.__repairSeen = window.__repairSeen || (api().get_backups_summary().then(r => { window.__repairSummary = r; window.__repairSeen = null; }), true)) && window.__repairSummary && window.__repairSummary.automatic && window.__repairSummary.automatic.count >= 2", 60000);
  await waitFor("!document.getElementById('backupCloseOverlay').classList.contains('open')", 30000);
  const summary = await evaluate("api().get_backups_summary()");
  check("the damaged backup was replaced by a new one", summary.automatic.count === 2, JSON.stringify(summary.automatic));
  check("a full replacement leaves no problem", (summary.problems || []).length === 0 && summary.problem === null,
    JSON.stringify(summary.problems));
  const warning = await evaluate("api().get_backup_warning()");
  check("no repair-failed warning", warning && warning.warning === null, JSON.stringify(warning));

  await click("#menu-file");
  await click('[data-menu-item="backup-restore"]');
  await waitFor("document.getElementById('backupsModalScrim').classList.contains('open') && document.getElementById('backupsKeptValue').textContent !== ''", 10000);
  const line = await evaluate("document.getElementById('backupsProblem').style.display === 'none' ? '' : document.getElementById('backupsProblem').textContent");
  check("File > Backup & Restore shows no problem line", line === "", line);
  await screenshot("repair-backups-window");
}
