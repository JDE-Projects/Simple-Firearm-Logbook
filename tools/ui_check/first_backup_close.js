// ui_drive first-backup-close scenario. Asks to close through File > Exit's
// action while the first automatic backup is still copying. The cover must
// switch to the finishing text, keep counting, and the app must close on its
// own once the backup is done. The scenario returns while the backup is still
// running; the driver's own close request then arrives as a second close
// click, which the app ignores while it finishes. The run folder's backups\
// is inspected afterward: one committed automatic backup, no close backup.

const COUNTING = /^Backing up your photos and documents\.\.\. (\d+) of (\d+)$/;
const FINISHING = /^Finishing the backup, then closing\.\.\. (\d+) of (\d+)$/;

export default async function firstBackupClose(helpers) {
  const { evaluate, waitFor, check, screenshot, fixture } = helpers;
  const text = () => evaluate("document.getElementById('backupCloseOverlayText').textContent");

  await waitFor("typeof api === 'function' && api() && typeof api().exit_app === 'function'", 10000);
  await waitFor(`/^Backing up your photos and documents\\.\\.\\. \\d+ of \\d+$/.test(document.getElementById('backupCloseOverlayText').textContent)`, 15000)
    .catch(() => {});
  const before = await text();
  const counting = COUNTING.exec(before);
  check("the first-backup cover shows a file count", !!counting, before);
  if (!counting) return;
  check("the count's total is every planted photo", Number(counting[2]) === fixture.photo_count, before);
  await screenshot("first-backup-counting", 0);

  await evaluate("exitApplication()");
  await waitFor(`document.getElementById('backupCloseOverlayText').textContent.startsWith('Finishing the backup, then closing...')`, 5000)
    .catch(() => {});
  const after = await text();
  const finishing = FINISHING.exec(after);
  check("closing partway switches the cover to the finishing text with the count", !!finishing, after);
  if (!finishing) return;
  check("the finishing count keeps the same total", finishing[2] === counting[2], `${before} -> ${after}`);
  check("the finishing count carries on from where it was", Number(finishing[1]) >= Number(counting[1]), `${before} -> ${after}`);
  check("the close was asked for partway through", Number(finishing[1]) < Number(finishing[2]), after);
  check("the cover stays up while finishing",
    await evaluate("document.getElementById('backupCloseOverlay').classList.contains('open')"), after);
  await screenshot("first-backup-finishing", 0);

  const start = Number(finishing[1]);
  let advanced = true;
  await waitFor(`(() => { const m = /^Finishing the backup, then closing\\.\\.\\. (\\d+) of \\d+$/.exec(document.getElementById('backupCloseOverlayText').textContent); return m && Number(m[1]) > ${start}; })()`, 5000)
    .catch(() => { advanced = false; });
  check("the finishing count keeps rising", advanced, await text());
}
