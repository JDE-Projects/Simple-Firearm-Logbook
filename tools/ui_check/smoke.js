// ui_drive smoke scenario for Simple Firearm Logbook (see
// build-tools/ui_drive/README.md for the helpers and how this is launched).
// The fixture plants one firearm with two photos and two documents, holding
// one of each open so its file cannot be removed. Drives the real window
// through opening the firearm, deleting each photo and document (a warning
// must appear only when the file stays on disk), adding a firearm with a
// missing field and then correctly, the link opener refusing another site,
// and a theme round trip confirmed through the real Python bridge.
//
// Does not cover: file pickers (adding photos or documents by hand,
// import, export, backup, restore), the update check, or the debug log.
// Never opens the system browser.

export default async function smoke(helpers) {
  const { click, type, evaluate, waitFor, check, screenshot, fixture } = helpers;
  const toastText = () => evaluate("document.getElementById('toast').style.display === 'block' ? document.getElementById('toast').textContent : ''");
  const hideToast = () => evaluate("clearTimeout(toastTimer); document.getElementById('toast').style.display = 'none'; true");

  // a) the page-to-Python link answers, with the real version.
  await waitFor("typeof api === 'function' && api() && typeof api().get_config === 'function'", 10000);
  const cfg = await evaluate("api().get_config()");
  check("get_config answers over the real bridge", !!cfg && cfg.ok === true, JSON.stringify(cfg));
  // The fixture's logbook has no automatic backup yet, so the first full
  // backup runs behind the cover right after the page loads.
  await waitFor("!document.getElementById('backupCloseOverlay').classList.contains('open')", 30000);
  await click("#menu-help");
  const aboutLabel = await evaluate("document.querySelector('[data-menu-item=\"about\"] > span:nth-child(2)').textContent");
  check("Help menu labels the About item plainly", aboutLabel === "About", aboutLabel);
  await click('[data-menu-item="about"]');
  await waitFor("document.getElementById('aboutModalScrim').classList.contains('open')", 5000);
  const aboutVersion = await evaluate("document.getElementById('aboutVersion').textContent");
  check("About shows the version get_config returned", aboutVersion === "Version " + cfg.version,
    `${aboutVersion} vs Version ${cfg.version}`);
  const aboutLinks = await evaluate("JSON.stringify([...document.querySelectorAll('#aboutLinks a')].map(a => [a.textContent, a.getAttribute('href'), a.target]))");
  check("About lists its three links, each opening outside the app window",
    JSON.stringify(JSON.parse(aboutLinks).map(l => l[0])) === JSON.stringify(["Website", "GitHub", "Buy me a coffee"]) &&
    JSON.parse(aboutLinks).every(l => l[1].startsWith("https://") && l[2] === "_blank"), aboutLinks);
  await screenshot("about");
  await click("#aboutModalClose");

  // b) the planted firearm is listed and opens.
  const rowSel = `tr[onclick="openDetail(${fixture.firearm_id})"]`;
  await waitFor(`document.querySelector('${rowSel}') !== null`, 10000);
  await click(rowSel);
  await waitFor("document.getElementById('detailWrap').style.display !== 'none'", 10000);
  const title = await evaluate("document.getElementById('detailTitle').textContent");
  check("the planted firearm opens in the detail view", title.includes("Glock") && title.includes("19"), title);
  await waitFor("document.querySelectorAll('.photo-thumb').length === 2", 10000);
  await waitFor("document.querySelectorAll('.document-row').length === 2", 10000);
  await screenshot("detail");

  // c) deleting a photo whose file can be removed: no warning.
  await hideToast();
  await click(`#thumb-${fixture.photo_free} .photo-del`);
  await waitFor("document.getElementById('deletePhotoModalScrim').classList.contains('open')", 5000);
  await click("#deletePhotoModalScrim .btn.danger");
  await waitFor(`document.getElementById('thumb-${fixture.photo_free}') === null`, 10000);
  check("a removable photo deletes with no warning", (await toastText()) === "", await toastText());

  // d) deleting a photo whose file is held open: record goes, warning shows.
  await click(`#thumb-${fixture.photo_locked} .photo-del`);
  await waitFor("document.getElementById('deletePhotoModalScrim').classList.contains('open')", 5000);
  await click("#deletePhotoModalScrim .btn.danger");
  await waitFor(`document.getElementById('thumb-${fixture.photo_locked}') === null`, 10000);
  const photoWarned = await waitFor("document.getElementById('toast').style.display === 'block'", 5000)
    .then(() => true).catch(() => false);
  const photoWarning = await toastText();
  check("a photo whose file stays on disk shows a plain-language warning",
    photoWarned && photoWarning.includes("could not be removed from disk") && !/errno|exception|traceback/i.test(photoWarning),
    photoWarning);
  await screenshot("photo-warning", 200);
  await hideToast();

  // e) the same two cases for documents.
  await click(`button[onclick="openDeleteAttachmentModal(${fixture.doc_free})"]`);
  await waitFor("document.getElementById('deleteAttachmentModalScrim').classList.contains('open')", 5000);
  await click("#deleteAttachmentModalScrim .btn.danger");
  await waitFor("document.querySelectorAll('.document-row').length === 1", 10000);
  check("a removable document deletes with no warning", (await toastText()) === "", await toastText());

  await click(`button[onclick="openDeleteAttachmentModal(${fixture.doc_locked})"]`);
  await waitFor("document.getElementById('deleteAttachmentModalScrim').classList.contains('open')", 5000);
  await click("#deleteAttachmentModalScrim .btn.danger");
  await waitFor("document.querySelectorAll('.document-row').length === 0", 10000);
  const docWarned = await waitFor("document.getElementById('toast').style.display === 'block'", 5000)
    .then(() => true).catch(() => false);
  const docWarning = await toastText();
  check("a document whose file stays on disk shows a plain-language warning",
    docWarned && docWarning.includes("could not be removed from disk") && !/errno|exception|traceback/i.test(docWarning),
    docWarning);
  await screenshot("document-warning", 200);
  await hideToast();

  // f) the link opener refuses any site but jde-projects.com. Only the
  // refused case is called, so no browser opens.
  const refused = await evaluate("api().open_url('https://example.com')");
  check("open_url refuses another site", !!refused && refused.ok === false, JSON.stringify(refused));

  // g) error path, then core workflow: add a firearm.
  const listBefore = await evaluate("api().list_firearms()");
  const ownedIn = r => (r && r.firearms || []).filter(f => f.disposition_status === "Owned").length;
  const counterNum = "document.querySelector('#ownedCounter .oc-num') ? document.querySelector('#ownedCounter .oc-num').textContent : ''";
  const counterBefore = await evaluate(counterNum);
  check("the owned counter shows the owned total", counterBefore === String(ownedIn(listBefore)),
    `${counterBefore} vs ${ownedIn(listBefore)}`);
  await click("button[onclick='showListView()']");
  await click("button[onclick='openAddFirearmModal()']");
  await waitFor("document.getElementById('firearmModalScrim').classList.contains('open')", 5000);
  // The dialog focuses Make on its own a moment after it opens. Typing before
  // that setup finishes has dropped the text, so wait for it, then confirm
  // the text landed: a miss fails here plainly instead of as a save timeout.
  const makeReady = await waitFor(
    "document.activeElement === document.getElementById('ff-make') && document.getElementById('ff-make').value === ''", 5000)
    .then(() => true).catch(() => false);
  check("the Add firearm dialog focuses an empty Make box", makeReady,
    await evaluate("(document.activeElement && document.activeElement.id) + ' / ' + JSON.stringify(document.getElementById('ff-make').value)"));
  if (!makeReady) return;
  await type("#ff-make", "Ruger");
  const makeValue = await evaluate("document.getElementById('ff-make').value");
  check("the typed make lands in the Make box", makeValue === "Ruger", JSON.stringify(makeValue));
  if (makeValue !== "Ruger") return;
  await type("#ff-model", "");
  await click("#firearmModalScrim .btn.primary");
  const errShown = await waitFor("document.getElementById('ff-err').textContent.trim().length > 0", 5000)
    .then(() => true).catch(() => false);
  const errText = await evaluate("document.getElementById('ff-err').textContent");
  check("a missing model is refused with a plain-language message",
    errShown && !/errno|exception|traceback/i.test(errText), errText);
  await type("#ff-model", "10/22");
  await click("#firearmModalScrim .btn.primary");
  await waitFor("!document.getElementById('firearmModalScrim').classList.contains('open')", 10000);
  // The detail page can still show the previously open firearm for a moment
  // after the dialog closes, so wait for the new title before checking it.
  const newTitleShown = await waitFor(
    "(t => t.includes('Ruger') && t.includes('10/22'))(document.getElementById('detailTitle').textContent)", 5000)
    .then(() => true).catch(() => false);
  const newTitle = await evaluate("document.getElementById('detailTitle').textContent");
  check("the new firearm saves and opens", newTitleShown, newTitle);
  const listAfter = await evaluate("api().list_firearms()");
  const count = r => (r && (r.firearms || r.items || [])).length;
  check("one firearm was added", count(listAfter) === count(listBefore) + 1,
    `${count(listBefore)} -> ${count(listAfter)}`);
  const counterUp = await waitFor(`(${counterNum}) === '${ownedIn(listBefore) + 1}'`, 5000)
    .then(() => true).catch(() => false);
  check("the owned counter goes up by one after an add", counterUp, await evaluate(counterNum));

  // h) theme round trip, screenshot of each, confirmed saved through Python.
  for (let i = 0; i < 2; i++) {
    const wasLight = await evaluate("document.body.classList.contains('light')");
    await click("#menu-settings");
    await click(`[data-menu-item="theme-${wasLight ? "dark" : "light"}"]`);
    await waitFor(`document.body.classList.contains('light') === ${!wasLight}`, 5000);
    await screenshot(wasLight ? "theme-dark" : "theme-light");
    const saved = await evaluate("api().get_config()");
    check(`theme toggle ${i + 1} was saved through Python`,
      saved.theme === (wasLight ? "dark" : "light"), JSON.stringify(saved.theme));
  }
}
