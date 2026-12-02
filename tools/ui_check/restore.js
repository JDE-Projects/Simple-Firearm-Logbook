// ui_drive restore scenario for Simple Firearm Logbook. The fixture plants a
// live logbook with two firearms and a backup zip holding only the first,
// and fills in the Windows Open dialog with the backup's path when it
// appears. Drives the real restore: pick the file, check the preview,
// restore, and confirm the logbook now matches the backup.
//
// Does not cover: a failed restore.

// The fixture's logbook has no automatic backup yet, so the first full backup
// starts just after launch and its cover sits over the window, taking clicks.
// Wait until that backup is saved and the cover is down before touching the page.
const firstBackupDone = "(window.__firstBackupAsked = window.__firstBackupAsked || (api().get_backups_summary().then(r => { window.__firstBackupSaved = !!(r && r.automatic && r.automatic.count); window.__firstBackupAsked = null; }), true)) && window.__firstBackupSaved === true && !document.getElementById('backupCloseOverlay').classList.contains('open')";

export default async function restore(helpers) {
  const { click, evaluate, waitFor, check, screenshot, fixture } = helpers;
  const makes = async () => {
    const r = await evaluate("api().list_firearms()");
    return (r.firearms || []).map(f => `${f.make} ${f.model}`).sort();
  };

  await waitFor("typeof api === 'function' && api() && typeof api().list_firearms === 'function'", 10000);
  check("the fixture wrote the backup", fixture.backup_ok === true, JSON.stringify(fixture));
  await waitFor(firstBackupDone, 60000);
  const before = await makes();
  check("the live logbook starts with both firearms",
    before.length === 2 && before.includes("Glock 19"), JSON.stringify(before));

  // a) pick the backup through the real Open dialog.
  await click("#menu-file");
  await click('[data-menu-item="restore"]');
  await waitFor("document.getElementById('restoreModalScrim').classList.contains('open')", 5000);
  await click("#restorePickBtn");
  const previewShown = await waitFor("document.getElementById('restorePreviewStep').style.display === ''", 30000)
    .then(() => true).catch(() => false);
  check("choosing the backup opens its preview", previewShown,
    await evaluate("document.getElementById('restore-err').textContent"));
  const confirmation = await evaluate("({title: document.getElementById('restoreModalTitle').textContent, message: document.getElementById('restoreModalMsg').textContent})");
  check("the zip confirmation names the selected file", confirmation.title === "Restore this backup?" && confirmation.message.includes("backup file ui-check-backup.zip"), JSON.stringify(confirmation));
  check("the confirmation says a Pre-restore backup is taken first", confirmation.message.includes("saved as a Pre-restore backup first"), confirmation.message);
  const summary = await evaluate("document.getElementById('restoreSummary').textContent");
  check("the preview counts the backup's one firearm", summary.includes("1 firearm,"), summary);
  check("the preview shows the backup date as YYYY-MM-DD HH:MM",
    /Backup made \d{4}-\d{2}-\d{2} \d{2}:\d{2} with/.test(summary), summary);
  const errBox = "(() => { const e = document.getElementById('restore-err'); return {display: getComputedStyle(e).display, height: e.offsetHeight}; })()";
  const emptyErr = await evaluate(errBox);
  check("the empty error line takes no space in the preview",
    emptyErr.display === "none" && emptyErr.height === 0, JSON.stringify(emptyErr));
  await evaluate("document.getElementById('restore-err').textContent = 'ui-check error'; true");
  const setErr = await evaluate(errBox);
  check("the error line shows once it has text",
    setErr.display !== "none" && setErr.height > 0, JSON.stringify(setErr));
  await evaluate("document.getElementById('restore-err').textContent = ''; true");
  await screenshot("restore-preview");

  // b) restore.
  await click("#restoreProceedBtn");
  const done = await waitFor("document.getElementById('restore-done-note').style.display === 'block'", 20000)
    .then(() => true).catch(() => false);
  const doneText = await evaluate("document.getElementById('restore-done-note').textContent || document.getElementById('restore-err').textContent");
  check("the restore completes", done, doneText);
  check("the done note says how to undo with the Pre-restore backup", doneText.includes("saved as a Pre-restore backup") && doneText.includes("File > Restore a backup"), doneText);
  const toast = await evaluate("(() => { const t = document.getElementById('toast'); return t.style.display + '|' + t.textContent; })()");
  check("a successful restore shows no error banner", !toast.startsWith("block"), toast);
  await screenshot("restore-done");
  await click("#restoreOkBtn");

  // c) the logbook now matches the backup.
  const after = await makes();
  check("the logbook matches the backup after restoring",
    after.length === 1 && after[0] === "Smith & Wesson 686", JSON.stringify(after));

  await click("#menu-file");
  await click('[data-menu-item="restore"]');
  await waitFor("document.getElementById('restoreAutomaticList').style.display === ''", 5000);
  const firstBackup = await evaluate("document.querySelector('#restoreAutomaticList .backup-row-title')?.textContent || ''");
  check("the new Pre-restore backup is first in the list", firstBackup.startsWith("Pre-restore,"), firstBackup);
  await evaluate("closeRestoreModal(); true");
}
