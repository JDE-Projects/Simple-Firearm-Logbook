// ui_drive automatic-restore scenario. The automatic-backup list arrives in a
// later phase, so this stages the fixture's known backup through the existing
// bridge before exercising the ordinary restore preview and commit.

export default async function restoreAutomatic(helpers) {
  const { click, evaluate, waitFor, check, screenshot, fixture } = helpers;

  await waitFor("typeof api === 'function' && api() && typeof api().restore_stage_automatic === 'function'", 10000);
  check("the fixture created an automatic backup", fixture.ok === true && !!fixture.backup_name, JSON.stringify(fixture));

  await click("#menu-file");
  await click('[data-menu-item="restore"]');
  await waitFor("document.getElementById('restoreModalScrim').classList.contains('open')", 5000);
  const staged = JSON.parse(await evaluate(`api().restore_stage_automatic(${JSON.stringify(fixture.backup_name)}).then(async r => {
    if (r.ok) {
      RESTORE.staging = r.staging;
      RESTORE.preview = r;
      await renderRestorePreviewStep();
    }
    return JSON.stringify(r);
  })`));
  check("the automatic backup stages for preview", staged.ok === true, JSON.stringify(staged));
  const summary = await evaluate("document.getElementById('restoreSummary').textContent");
  check("the preview shows one firearm, photo, and document",
    summary.includes("1 firearm(s)") && summary.includes("1 photo(s)") && summary.includes("1 document(s)"), summary);
  await screenshot("restore-automatic-preview");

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
