// ui_drive first-backup scenario. The initial full automatic backup starts
// after the page loads, remains covered while files copy, then commits.
export default async function firstBackup(helpers) {
  const { evaluate, waitFor, check } = helpers;

  await waitFor("typeof api === 'function' && api() && typeof api().get_backups_summary === 'function'", 10000);
  const cover = "document.getElementById('backupCloseOverlay').classList.contains('open')";
  let appeared = true;
  await waitFor(cover, 5000).catch(() => { appeared = false; });
  const text = await evaluate("document.getElementById('backupCloseOverlayText').textContent");
  check("the first-backup cover appears", appeared, text);
  check("the first-backup cover identifies photos and documents", text.startsWith("Backing up your photos and documents..."), text);

  await waitFor(`!(${cover})`, 15000);
  const summary = await evaluate("api().get_backups_summary()");
  check("a committed automatic backup exists", !!(summary && summary.automatic && summary.automatic.count), JSON.stringify(summary));
}
