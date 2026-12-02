// ui_drive backup-window scenario. Verifies the File menu window, its empty
// extension seam, automatic-backup deletion and replacement, and saved manual
// backup location wording after the manual file moves.

export default async function backupsWindow(helpers) {
  const { click, evaluate, waitFor, check, screenshot, fixture } = helpers;
  const isOpen = id => `document.getElementById('${id}').classList.contains('open')`;

  await waitFor("typeof api === 'function' && api() && typeof api().get_backups_summary === 'function'", 10000);
  check("the fixture planted two automatic backups", fixture.ok === true, JSON.stringify(fixture));

  // The fixture keeps the problem note in place; wait until the app sees it.
  await waitFor("(window.__problemSeen = window.__problemSeen || (api().get_backups_summary().then(r => { window.__problemReady = !!(r && r.problem); window.__problemSeen = null; }), true)) && window.__problemReady === true", 60000);
  await click("#menu-file");
  await click('[data-menu-item="backup"]');
  await waitFor(isOpen("backupsModalScrim") + " && document.getElementById('backupsManualValue').textContent !== ''", 10000);
  const manualLine = await evaluate("document.getElementById('backupsManualValue').textContent");
  check("T1 File > Backups opens the window with the manual path",
    manualLine.includes(fixture.manual_path) && !manualLine.includes("last saved to"), manualLine);

  const summary = await evaluate("({last: document.getElementById('backupsLastValue').textContent, kept: document.getElementById('backupsKeptValue').textContent})");
  const listed = await evaluate("api().list_automatic_backups().then(r => r.length)");
  check("T2 Last backup and Kept facts count every listed backup (the two planted, plus the launch backup when one ran)",
    listed >= 2 && summary.last !== "None yet" && summary.kept.startsWith(`${listed}, using `), `${listed} listed: ${JSON.stringify(summary)}`);
  const problem = await evaluate("document.getElementById('backupsProblem').textContent");
  check("T3 the planted backup problem is visible", problem === fixture.problem, problem);
  await screenshot("backups-window");

  const seam = await evaluate(`(() => {
    const modal = document.querySelector('#backupsModalScrim .modal');
    const slot = document.getElementById('backupsSlot');
    const withSlot = modal.getBoundingClientRect().height;
    slot.remove();
    const withoutSlot = modal.getBoundingClientRect().height;
    document.getElementById('backupsDetails').insertBefore(slot, document.getElementById('backupsRestoreBtn').closest('section'));
    const marker = document.createElement('div');
    marker.style.height = '20px';
    slot.appendChild(marker);
    const withMarker = modal.getBoundingClientRect().height;
    marker.remove();
    return {withSlot, withoutSlot, withMarker, registered: window.SFL.slots.backups === slot};
  })()`);
  check("T4 an empty backups slot leaves no gap", Math.abs(seam.withSlot - seam.withoutSlot) <= 0.5, JSON.stringify(seam));
  check("T5 the live backups slot makes room for a 20 px marker",
    seam.registered && seam.withMarker >= seam.withSlot + 19.5, JSON.stringify(seam));

  await click("#backupsDeleteBtn");
  await click("#backupsDeleteConfirmBtn");
  await waitFor("document.getElementById('backupsDeletedOffer').style.display === ''", 10000);
  const deleteLineHidden = await evaluate("document.getElementById('backupsDeleteLine').style.display === 'none'");
  check("T6 deleting every automatic backup hides the delete line at Kept 0", deleteLineHidden, String(deleteLineHidden));
  await click("#backupsTakeNowBtn");
  await waitFor("document.getElementById('backupsDetails').style.display === ''", 30000);
  const afterReplacement = await evaluate("document.getElementById('backupsKeptValue').textContent");
  check("T7 delete all then Back up now leaves Kept 1", afterReplacement.startsWith("1, using "), afterReplacement);

  // The fixture moves the manual file once the automatic backups are deleted.
  await waitFor("(window.__movedSeen = window.__movedSeen || (api().get_backups_summary().then(r => { window.__movedReady = !!(r && r.manual && !r.manual.exists); window.__movedSeen = null; }), true)) && window.__movedReady === true", 30000);
  await evaluate("closeBackupsModal(); true");
  await click("#menu-file");
  await click('[data-menu-item="backup"]');
  await waitFor(isOpen("backupsModalScrim") + " && document.getElementById('backupsManualValue').textContent.includes('last saved to')", 10000).catch(() => {});
  const movedLine = await evaluate("document.getElementById('backupsManualValue').textContent");
  check("T8 a moved manual backup says last saved to", movedLine.includes("last saved to"), movedLine);
}
