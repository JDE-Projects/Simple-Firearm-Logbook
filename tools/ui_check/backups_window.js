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
  await click('[data-menu-item="backup-restore"]');
  await waitFor(isOpen("backupsModalScrim") + " && document.getElementById('backupsManualValue').textContent !== ''", 10000);
  const manualLine = await evaluate("document.getElementById('backupsManualValue').textContent");
  check("T1 File > Backup & Restore opens the window with the manual path",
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
    document.getElementById('backupsDetails').append(slot);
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

  // A tall marker stands in for extension content that outgrows the window.
  const tallFit = (panelId, scrollerId, slotId, closeId) => evaluate(`(() => {
    const marker = document.createElement('div');
    marker.style.height = '3000px';
    document.getElementById('${slotId}').appendChild(marker);
    const scroller = document.getElementById('${scrollerId}');
    scroller.scrollTop = scroller.scrollHeight;
    const modal = document.querySelector('#backupsModalScrim .modal').getBoundingClientRect();
    const close = document.getElementById('${closeId}').getBoundingClientRect();
    const tabs = document.getElementById('backupsTabs');
    const result = {
      panelShown: document.getElementById('${panelId}').getBoundingClientRect().height > 0,
      modalTop: modal.top, modalBottom: modal.bottom, windowHeight: window.innerHeight,
      closeHeight: close.height, closeBottom: close.bottom, scrolled: scroller.scrollTop,
      markerBottom: marker.getBoundingClientRect().bottom, scrollerBottom: scroller.getBoundingClientRect().bottom,
      tabsCut: tabs.scrollHeight - tabs.clientHeight,
    };
    marker.remove();
    scroller.scrollTop = 0;
    return result;
  })()`);
  const fits = r => r.panelShown && r.modalTop >= 0 && r.modalBottom <= r.windowHeight
    && r.closeHeight > 0 && r.closeBottom <= r.modalBottom && r.scrolled > 0
    && r.markerBottom <= r.scrollerBottom + 1 && r.tabsCut <= 0;
  const tallBackup = await tallFit("backupsBackupPanel", "backupsDetails", "backupsSlot", "backupsCloseBtn");
  check("a tall Backup tab scrolls its sections and keeps Close inside the window", fits(tallBackup), JSON.stringify(tallBackup));

  await click("#backupsDeleteBtn");
  check("the tab row hides during the delete question",
    await evaluate("document.getElementById('backupsTabs').style.display === 'none'"), "");
  await screenshot("backups-delete-question");
  await click("#backupsDeleteCancelBtn");
  check("Cancel brings back the summary and the tab row",
    await evaluate("document.getElementById('backupsDetails').style.display === '' && document.getElementById('backupsTabs').style.display === ''"), "");
  await click("#backupsDeleteBtn");
  await click("#backupsDeleteConfirmBtn");
  await waitFor("document.getElementById('backupsDeletedOffer').style.display === ''", 10000);
  const deleteLineHidden = await evaluate("document.getElementById('backupsDeleteLine').style.display === 'none'");
  check("T6 deleting every automatic backup hides the delete line at Kept 0", deleteLineHidden, String(deleteLineHidden));
  check("the tab row stays hidden on the Back up now offer",
    await evaluate("document.getElementById('backupsTabs').style.display === 'none'"), "");
  await screenshot("backups-offer");
  await click("#backupsTakeNowBtn");
  await waitFor("document.getElementById('backupsDetails').style.display === ''", 30000);
  const afterReplacement = await evaluate("document.getElementById('backupsKeptValue').textContent");
  check("T7 delete all then Back up now leaves Kept 1", afterReplacement.startsWith("1, using "), afterReplacement);
  check("the tab row returns after Back up now",
    await evaluate("document.getElementById('backupsTabs').style.display === ''"), "");

  await evaluate("document.getElementById('backupsBackupTab').focus(); document.getElementById('backupsBackupTab').dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowRight', bubbles:true, cancelable:true})); true");
  const arrowRight = await waitFor("document.getElementById('backupsRestorePanel').style.display === ''", 5000).then(() => true, () => false);
  check("ArrowRight on the Backup tab opens the Restore tab", arrowRight, "");
  await evaluate("document.getElementById('restorePreviewStep').style.display = ''; true");
  const tallRestore = await tallFit("backupsRestorePanel", "restorePreviewStep", "restoreSlot", "restoreCancelBtn");
  await evaluate("document.getElementById('restorePreviewStep').style.display = 'none'; true");
  check("a tall restore preview scrolls and keeps its buttons inside the window", fits(tallRestore), JSON.stringify(tallRestore));
  await evaluate("document.getElementById('backupsRestoreBtn').dispatchEvent(new KeyboardEvent('keydown', {key:'ArrowLeft', bubbles:true, cancelable:true})); true");
  const arrowLeft = await waitFor("document.getElementById('backupsBackupPanel').style.display === ''", 5000).then(() => true, () => false);
  check("ArrowLeft on the Restore tab returns to the Backup tab", arrowLeft, "");

  // The fixture moves the manual file once the automatic backups are deleted.
  await waitFor("(window.__movedSeen = window.__movedSeen || (api().get_backups_summary().then(r => { window.__movedReady = !!(r && r.manual && !r.manual.exists); window.__movedSeen = null; }), true)) && window.__movedReady === true", 30000);
  await evaluate("closeBackupsModal(); true");
  await click("#menu-file");
  await click('[data-menu-item="backup-restore"]');
  await waitFor(isOpen("backupsModalScrim") + " && document.getElementById('backupsManualValue').textContent.includes('last saved to')", 10000).catch(() => {});
  const movedLine = await evaluate("document.getElementById('backupsManualValue').textContent");
  check("T8 a moved manual backup says last saved to", movedLine.includes("last saved to"), movedLine);
}
