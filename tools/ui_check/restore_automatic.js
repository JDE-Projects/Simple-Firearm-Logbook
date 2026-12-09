// ui_drive automatic-restore scenario. Picks the fixture's backup from the
// automatic-backup list, then exercises the ordinary restore preview and commit.

export default async function restoreAutomatic(helpers) {
  const { click, press, evaluate, waitFor, check, screenshot, fixture } = helpers;

  await waitFor("typeof api === 'function' && api() && typeof api().restore_stage_automatic === 'function'", 10000);
  check("the fixture created an automatic backup", fixture.ok === true && !!fixture.backup_name, JSON.stringify(fixture));

  // The window sometimes drops this run's first click even with the page
  // loaded and the menu free, so click once more if File hasn't opened.
  // Never click an open menu again: that would close it.
  const fileOpen = "document.getElementById('menu-dropdown-file').classList.contains('open')";
  await click("#menu-file");
  const openedFirst = await waitFor(fileOpen, 2000).then(() => true, () => false);
  if (!openedFirst && !(await evaluate(fileOpen))) await click("#menu-file");
  await waitFor(fileOpen, 5000);
  await click('[data-menu-item="backup-restore"]');
  await waitFor("document.getElementById('backupsModalScrim').classList.contains('open')", 5000);
  await click("#backupsRestoreBtn");
  const row = `[data-backup-name="${fixture.backup_name}"]`;
  await waitFor(`document.querySelector(${JSON.stringify(row)}) !== null`, 5000);
  const listView = await evaluate(`({heading: document.getElementById('restoreListHeading').style.display, detail: document.querySelector(${JSON.stringify(row)} + ' .backup-row-detail').textContent})`);
  check("the list shows its heading and singular counts", listView.heading === "" && listView.detail === "1 firearm, 1 photo, 1 document", JSON.stringify(listView));
  await click(row);
  const staged = await waitFor("document.getElementById('restorePreviewStep').style.display === ''", 30000)
    .then(() => true, () => false);
  check("the automatic backup stages for preview", staged,
    await evaluate("document.getElementById('restore-err').textContent"));
  const confirmation = await evaluate("({message: document.getElementById('restoreModalMsg').textContent})");
  check("the automatic confirmation names the chosen backup", confirmation.message.startsWith("Restore the Automatic backup from"), JSON.stringify(confirmation));
  const summary = await evaluate("document.getElementById('restoreSummary').textContent");
  check("the preview shows one firearm, photo, and document",
    summary.includes("1 firearm, 1 photo, 1 document."), summary);
  await screenshot("restore-automatic-preview");

  // Switching to the Backup tab mid-preview drops the staged copy.
  await evaluate(`(() => { const a = api(); window.restoreCancelOriginal = a.restore_cancel; window.restoreCancelCalls = 0;
    a.restore_cancel = (...args) => { window.restoreCancelCalls += 1; return window.restoreCancelOriginal.apply(a, args); }; return true; })()`);
  await click("#backupsBackupTab");
  await waitFor("document.getElementById('backupsBackupPanel').style.display === ''", 5000);
  const leftPreview = await evaluate("({cancels: window.restoreCancelCalls, staging: RESTORE.staging, restorePanel: document.getElementById('backupsRestorePanel').style.display})");
  check("switching to Backup mid-preview discards the staged restore",
    leftPreview.cancels === 1 && leftPreview.staging === null && leftPreview.restorePanel === "none", JSON.stringify(leftPreview));
  await evaluate("api().restore_cancel = window.restoreCancelOriginal; true");
  await click("#backupsRestoreBtn");
  await waitFor(`document.querySelector(${JSON.stringify(row)}) !== null`, 5000);
  check("returning to Restore shows the list, not the old preview",
    await evaluate("document.getElementById('restorePreviewStep').style.display === 'none'"), "");
  await click(row);
  await waitFor("document.getElementById('restorePreviewStep').style.display === ''", 30000);

  await click("#restoreCancelBtn");
  await waitFor("document.getElementById('restoreAutomaticList').style.display === ''", 5000);
  const afterBack = await evaluate(`({
    message: document.getElementById('restoreModalMsg').textContent,
    left: document.getElementById('restoreCancelBtn').textContent,
    staging: RESTORE.staging,
    preview: RESTORE.preview
  })`);
  check("Back returns to the list with Close and clears the staged restore state", afterBack.message.includes("backed up first") && afterBack.left === "Close" && afterBack.staging === null && afterBack.preview === null, JSON.stringify(afterBack));

  await click(row);
  await waitFor("document.getElementById('restorePreviewStep').style.display === ''", 30000);

  await click("#restoreProceedBtn");
  const done = await waitFor("document.getElementById('restore-done-note').style.display === 'block'", 20000)
    .then(() => true).catch(() => false);
  check("the automatic restore completes", done,
    await evaluate("document.getElementById('restore-err').textContent"));
  await screenshot("restore-automatic-done");

  const restored = await evaluate(`api().list_firearms().then(async r => {
    if (!r.ok || r.firearms.length !== 1) return JSON.stringify(r);
    const detail = await api().get_firearm(r.firearms[0].id);
    return JSON.stringify({list: r, detail});
  })`);
  const parsed = JSON.parse(restored || "{}");
  check("the restored logbook has only the backed-up firearm, photo, and document",
    parsed.list && parsed.list.firearms.length === 1 &&
    parsed.list.firearms[0].make === "Smith & Wesson" &&
    parsed.detail && parsed.detail.photos.length === 1 && parsed.detail.attachments.length === 1,
    restored);

  // A finished restore has already reloaded the firearm list behind the window.
  await click("#backupsBackupTab");
  const listReloaded = await waitFor("FIREARMS.length === 1 && FIREARMS[0].make === 'Smith & Wesson'", 10000).then(() => true, () => false);
  check("after a restore the list behind the window shows the restored firearms", listReloaded,
    await evaluate("JSON.stringify(FIREARMS.map(f => f.make))"));
  check("the Restore tab has no second title under the window's own",
    await evaluate("document.querySelectorAll('#backupsModalScrim h3').length === 1"), "");

  // Escape closes the window, but not while its buttons are busy.
  const windowOpen = "document.getElementById('backupsModalScrim').classList.contains('open')";
  await evaluate("document.getElementById('backupsCloseBtn').disabled = true; document.getElementById('backupsCloseBtn').focus(); true");
  await press("Escape");
  check("Escape leaves the window open while it is busy", await evaluate(windowOpen), "");
  await evaluate("document.getElementById('backupsCloseBtn').disabled = false; document.getElementById('backupsCloseBtn').focus(); true");
  await press("Escape");
  check("Escape closes Backup & Restore", await waitFor("!" + windowOpen, 5000).then(() => true, () => false), "");
}
