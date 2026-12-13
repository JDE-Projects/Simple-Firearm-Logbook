// ui_drive sync-folder scenario, reverse case. No sync folder is set for the
// app, so the Automatic backups section has no cloud-sync note.

// The fresh logbook's first automatic backup starts at launch and its cover
// takes clicks, so wait until it is saved and the cover is down.
const firstBackupDone = "(window.__firstBackupAsked = window.__firstBackupAsked || (api().get_backups_summary().then(r => { window.__firstBackupSaved = !!(r && r.automatic && r.automatic.count); window.__firstBackupAsked = null; }), true)) && window.__firstBackupSaved === true && !document.getElementById('backupCloseOverlay').classList.contains('open')";

export default async function syncFolderNone(helpers) {
  const { click, evaluate, waitFor, check, screenshot } = helpers;

  await waitFor("typeof api === 'function' && api() && typeof api().get_backups_summary === 'function'", 10000);
  await waitFor(firstBackupDone, 60000);
  await click("#menu-file");
  await click('[data-menu-item="backup-restore"]');
  await waitFor("document.getElementById('backupsModalScrim').classList.contains('open') && document.getElementById('backupsLastValue').textContent !== ''", 10000);
  const flag = await evaluate("api().get_backups_summary().then(r => r.in_sync_folder)");
  check("N1 the app reports it is not in a sync folder", flag === false, String(flag));
  const hidden = await evaluate("document.getElementById('backupsSyncNote').style.display === 'none'");
  check("N2 the cloud-sync note stays hidden", hidden, String(hidden));
  await screenshot("sync-note-hidden");
}
