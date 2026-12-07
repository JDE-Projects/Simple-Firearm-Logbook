// ui_drive automatic-restore scenario. Picks the fixture's backup from the
// automatic-backup list, then exercises the ordinary restore preview and commit.

export default async function restoreAutomatic(helpers) {
  const { click, evaluate, waitFor, check, screenshot, fixture } = helpers;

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
  await click('[data-menu-item="restore"]');
  await waitFor("document.getElementById('restoreModalScrim').classList.contains('open')", 5000);
  const row = `[data-backup-name="${fixture.backup_name}"]`;
  await waitFor(`document.querySelector(${JSON.stringify(row)}) !== null`, 5000);
  const listView = await evaluate(`({heading: document.getElementById('restoreListHeading').style.display, detail: document.querySelector(${JSON.stringify(row)} + ' .backup-row-detail').textContent})`);
  check("the list shows its heading and singular counts", listView.heading === "" && listView.detail === "1 firearm, 1 photo, 1 document", JSON.stringify(listView));
  await click(row);
  const staged = await waitFor("document.getElementById('restorePreviewStep').style.display === ''", 30000)
    .then(() => true, () => false);
  check("the automatic backup stages for preview", staged,
    await evaluate("document.getElementById('restore-err').textContent"));
  const confirmation = await evaluate("({title: document.getElementById('restoreModalTitle').textContent, message: document.getElementById('restoreModalMsg').textContent})");
  check("the automatic confirmation names the chosen backup", confirmation.title === "Restore this backup?" && confirmation.message.includes("Automatic backup from"), JSON.stringify(confirmation));
  const summary = await evaluate("document.getElementById('restoreSummary').textContent");
  check("the preview shows one firearm, photo, and document",
    summary.includes("1 firearm, 1 photo, 1 document."), summary);
  await screenshot("restore-automatic-preview");

  await click("#restoreCancelBtn");
  await waitFor("document.getElementById('restoreAutomaticList').style.display === ''", 5000);
  const afterBack = await evaluate(`({
    title: document.getElementById('restoreModalTitle').textContent,
    left: document.getElementById('restoreCancelBtn').textContent,
    staging: RESTORE.staging,
    preview: RESTORE.preview
  })`);
  check("Back returns to the list with Cancel and clears the staged restore state", afterBack.title === "Restore a backup" && afterBack.left === "Cancel" && afterBack.staging === null && afterBack.preview === null, JSON.stringify(afterBack));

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
  await click("#restoreOkBtn");
}
