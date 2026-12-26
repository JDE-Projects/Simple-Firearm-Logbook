// ui_drive close-unchanged scenario. Changes nothing; the driver's normal
// close must exit straight away with no new backup.

// The fixture's logbook has no automatic backup yet, so the first full backup
// starts just after launch. Wait until it is saved and its cover is down.
const firstBackupDone = "(window.__firstBackupAsked = window.__firstBackupAsked || (api().get_backups_summary().then(r => { window.__firstBackupSaved = !!(r && r.automatic && r.automatic.count); window.__firstBackupAsked = null; }), true)) && window.__firstBackupSaved === true && !document.getElementById('backupCloseOverlay').classList.contains('open')";

export default async function closeUnchanged(helpers) {
  const { waitFor, check, evaluate } = helpers;
  await waitFor("typeof api === 'function' && api() && typeof api().list_firearms === 'function'", 10000);
  await waitFor("document.body.textContent.includes('Glock')", 5000);
  await waitFor(firstBackupDone, 60000);
  const hidden = await evaluate("getComputedStyle(document.getElementById('backupCloseOverlay')).display");
  check("the Backing up overlay is hidden while the app is in use", hidden === "none", hidden);
}
