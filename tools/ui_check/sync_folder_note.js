// ui_drive sync-folder scenario. The manifest points OneDrive at the run
// folder's copy of the app, so the Automatic backups section shows the
// cloud-sync note in plain (not amber) text.

// The fresh logbook's first automatic backup starts at launch and its cover
// takes clicks, so wait until it is saved and the cover is down.
const firstBackupDone = "(window.__firstBackupAsked = window.__firstBackupAsked || (api().get_backups_summary().then(r => { window.__firstBackupSaved = !!(r && r.automatic && r.automatic.count); window.__firstBackupAsked = null; }), true)) && window.__firstBackupSaved === true && !document.getElementById('backupCloseOverlay').classList.contains('open')";

export default async function syncFolderNote(helpers) {
  const { click, evaluate, waitFor, check, screenshot } = helpers;

  await waitFor("typeof api === 'function' && api() && typeof api().get_backups_summary === 'function'", 10000);
  await waitFor(firstBackupDone, 60000);
  await click("#menu-file");
  await click('[data-menu-item="backup-restore"]');
  await waitFor("document.getElementById('backupsModalScrim').classList.contains('open') && document.getElementById('backupsLastValue').textContent !== ''", 10000);
  await waitFor("document.getElementById('backupsSyncNote').style.display === ''", 10000).catch(() => {});
  const note = await evaluate(`(() => {
    const el = document.getElementById('backupsSyncNote');
    return {shown: el.style.display === '' && el.getBoundingClientRect().height > 0,
            text: el.textContent, className: el.className,
            inSummary: el.closest('#backupsSummary') !== null,
            onMain: document.querySelectorAll('#backupsSyncNote').length};
  })()`);
  check("S1 the cloud-sync note shows in Automatic backups", note.shown && note.inSummary, JSON.stringify(note));
  check("S2 the note has the exact wording",
    note.text === "This folder is inside a cloud-sync folder. Sync tools can damage backups. Keeping the app outside it is safer.", note.text);
  check("S3 the note uses plain explain styling, not the amber problem style", note.className === "bk-explain", note.className);
  check("S4 the note appears only once in the page", note.onMain === 1, String(note.onMain));
  await screenshot("sync-note-shown");
}
