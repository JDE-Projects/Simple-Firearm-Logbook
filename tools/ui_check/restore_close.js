// ui_drive restore-close scenario for Simple Firearm Logbook. Uses the
// restore fixture: picks the backup through the real Open dialog and leaves
// the preview open, so the driver closes the app mid-preview. The scenario
// reports the staging folder beside the data that the backup was unpacked
// into; the person running the check confirms that folder is gone once the
// app has closed, since a scenario cannot look after the app exits.

// The fixture's logbook has no automatic backup yet, so the first full backup
// starts just after launch and its cover sits over the window, taking clicks.
// Wait until that backup is saved and the cover is down before touching the page.
const firstBackupDone = "(window.__firstBackupAsked = window.__firstBackupAsked || (api().get_backups_summary().then(r => { window.__firstBackupSaved = !!(r && r.automatic && r.automatic.count); window.__firstBackupAsked = null; }), true)) && window.__firstBackupSaved === true && !document.getElementById('backupCloseOverlay').classList.contains('open')";

export default async function restoreClose(helpers) {
  const { click, evaluate, waitFor, check, screenshot, fixture } = helpers;

  await waitFor("typeof api === 'function' && api() && typeof api().list_firearms === 'function'", 10000);
  check("the fixture wrote the backup", fixture.backup_ok === true, JSON.stringify(fixture));
  await waitFor(firstBackupDone, 60000);

  await click("#menu-file");
  await click('[data-menu-item="backup-restore"]');
  await waitFor("document.getElementById('backupsModalScrim').classList.contains('open')", 5000);
  await click("#backupsRestoreBtn");
  await click("#restorePickBtn");
  const previewShown = await waitFor("document.getElementById('restorePreviewStep').style.display === ''", 30000)
    .then(() => true).catch(() => false);
  check("choosing the backup opens its preview", previewShown,
    await evaluate("document.getElementById('restore-err').textContent"));

  const staging = await evaluate("RESTORE.staging");
  check(`the backup was unpacked for the preview: ${staging}`,
    typeof staging === "string" && /\.sfl_zip_restore_stage-/.test(staging), String(staging));
  await screenshot("restore-preview-left-open");
}
