// ui_drive backup-location-fail scenario for Simple Firearm Logbook. The
// fixture holds the settings file open so saving it fails, and fills in the
// Windows Save dialog with a backup path. Saving a backup must still write
// the zip, and the result box must warn that the app couldn't record where
// it was saved, instead of reporting a plain success.

// The fixture's logbook has no automatic backup yet, so the first full backup
// starts just after launch and its cover sits over the window, taking clicks.
// Wait until that backup is saved and the cover is down before touching the page.
const firstBackupDone = "(window.__firstBackupAsked = window.__firstBackupAsked || (api().get_backups_summary().then(r => { window.__firstBackupSaved = !!(r && r.automatic && r.automatic.count); window.__firstBackupAsked = null; }), true)) && window.__firstBackupSaved === true && !document.getElementById('backupCloseOverlay').classList.contains('open')";
const isOpen = id => `document.getElementById('${id}').classList.contains('open')`;

export default async function backupLocationFail(helpers) {
  const { click, evaluate, waitFor, check, screenshot, fixture } = helpers;

  await waitFor("typeof api === 'function' && api() && typeof api().create_backup === 'function'", 10000);
  check("the fixture planted a firearm", fixture && fixture.firearm_ok === true, JSON.stringify(fixture));
  await waitFor(firstBackupDone, 60000);

  await click("#menu-file");
  await click('[data-menu-item="backup-restore"]');
  const backupsOpen = await waitFor(isOpen("backupsModalScrim"), 5000).then(() => true, () => false);
  check("Backups opens its window", backupsOpen, "");
  await click("#backupsManualBtn");
  const shown = await waitFor(isOpen("backupResultModalScrim"), 45000).then(() => true, () => false);
  const result = await evaluate("({title: document.getElementById('backupResultTitle').textContent, path: document.getElementById('backupResultPath').textContent, note: document.getElementById('backupResultNote').textContent, noteShown: document.getElementById('backupResultNote').style.display !== 'none', warnIcon: document.getElementById('backupResultIcon').classList.contains('warn')})");
  check("the backup is saved to the chosen path",
    shown && result.path.replace(/\//g, "\\").toLowerCase() === fixture.backup_path.toLowerCase(), JSON.stringify(result));
  check("the result box warns instead of reporting a plain success",
    result.title === "Backup saved with a warning" && result.warnIcon, JSON.stringify(result));
  check("the warning says the location couldn't be recorded",
    result.noteShown && result.note.includes("couldn't record where it was saved"), result.note);
  await screenshot("backup-location-fail");
  if (shown) await evaluate("closeBackupResultModal(); true");
}
