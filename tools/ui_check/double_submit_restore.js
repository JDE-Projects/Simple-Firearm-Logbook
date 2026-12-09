// ui_drive double-submit scenario for the restore dialog. Uses the restore
// fixture. Registers a slow restore collect hook so the restore stays in
// flight for a moment, then checks the restore dialog's buttons are off (so
// "Restore this backup" can't start a second restore and Cancel can't delete
// the unpacked backup mid-restore), that the restore ran once, and that the
// OK button works afterwards.

// The fixture's logbook has no automatic backup yet, so the first full backup
// starts just after launch and its cover sits over the window, taking clicks.
// Wait until that backup is saved and the cover is down before touching the page.
const firstBackupDone = "(window.__firstBackupAsked = window.__firstBackupAsked || (api().get_backups_summary().then(r => { window.__firstBackupSaved = !!(r && r.automatic && r.automatic.count); window.__firstBackupAsked = null; }), true)) && window.__firstBackupSaved === true && !document.getElementById('backupCloseOverlay').classList.contains('open')";

export default async function doubleSubmitRestore(helpers) {
  const { click, evaluate, waitFor, check, screenshot, fixture } = helpers;

  await waitFor("typeof api === 'function' && api() && typeof api().list_firearms === 'function'", 10000);
  check("the fixture wrote the backup", fixture.backup_ok === true, JSON.stringify(fixture));
  await waitFor(firstBackupDone, 60000);

  await evaluate(`(() => {
    window.restoreCollects = 0;
    window.SFL.onDialog('restore', {
      collect() {
        window.restoreCollects += 1;
        return new Promise(resolve => setTimeout(() => resolve({ok: true}), 600));
      },
    });
    return true;
  })()`);

  await click("#menu-file");
  await click('[data-menu-item="backup-restore"]');
  await waitFor("document.getElementById('backupsModalScrim').classList.contains('open')", 5000);
  await click("#backupsRestoreBtn");
  await click("#restorePickBtn");
  await waitFor("document.getElementById('restorePreviewStep').style.display === ''", 30000);

  // Click Restore this backup twice at once.
  const during = await evaluate(`(() => {
    const proceed = document.getElementById('restoreProceedBtn');
    const cancel = document.getElementById('restoreCancelBtn');
    proceed.click();
    proceed.click();
    return {
      proceedOff: proceed.disabled,
      cancelOff: cancel.disabled,
    };
  })()`);
  check("restore: Restore this backup and Cancel are off while restoring",
    during.proceedOff && during.cancelOff, JSON.stringify(during));

  const done = await waitFor("document.getElementById('restore-done-note').style.display === 'block'", 20000)
    .then(() => true).catch(() => false);
  check("restore: the restore completes", done,
    await evaluate("document.getElementById('restore-err').textContent"));
  const collects = await evaluate("window.restoreCollects");
  check("restore: the restore ran once", collects === 1, String(collects));
  const okOn = await evaluate("!document.getElementById('restoreOkBtn').disabled");
  check("restore: the OK button works afterwards", okOn, String(okOn));
  await screenshot("double-submit-restore-done");
  await click("#restoreOkBtn");
}
