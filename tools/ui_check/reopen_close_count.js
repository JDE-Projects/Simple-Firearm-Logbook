// ui_drive reopen-close-count scenario. Opens a logbook whose first backup
// is already committed: no backing-up cover may appear. Adds one photo, then
// leaves the app open for the driver's normal close (WM_CLOSE), which backs
// up only that photo. The close cover's "1 of 1" shows too briefly to read
// here (pytest test_1d_35 checks its text); the run folder's backups\ is
// inspected afterward: a second automatic backup holding one new file.

export default async function reopenCloseCount(helpers) {
  const { evaluate, waitFor, check, fixture } = helpers;
  const cover = "document.getElementById('backupCloseOverlay').classList.contains('open')";

  await waitFor("typeof api === 'function' && api() && typeof api().add_photos_from_data === 'function'", 10000);
  await waitFor("document.body.textContent.includes('Glock')", 5000);
  let appeared = true;
  await waitFor(cover, 3000).catch(() => { appeared = false; });
  check("reopening after the first backup shows no backing-up cover", !appeared,
    await evaluate("document.getElementById('backupCloseOverlayText').textContent"));

  const summary = await evaluate("api().get_backups_summary()");
  check("the first automatic backup is listed", !!(summary && summary.automatic && summary.automatic.count === 1),
    JSON.stringify(summary));

  const added = await evaluate(
    `api().add_photos_from_data(${fixture.firearm_id}, [{name: "added.jpg", data: ${JSON.stringify(fixture.photo_jpeg)}}])`
  );
  check("one photo is added before close", !!(added && added.ok), JSON.stringify(added));
  check("the cover stays hidden while the app is in use", !(await evaluate(cover)), "");
}
