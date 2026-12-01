// ui_drive close-backup scenario. Saves one change, then leaves the app open
// for the driver's normal close (WM_CLOSE). The close backup runs then; the
// run folder's backups\ is inspected afterward. Also shows the "Backing
// up..." overlay in both themes for a look check.

export default async function closeBackup(helpers) {
  const { evaluate, waitFor, check, screenshot } = helpers;

  await waitFor("typeof api === 'function' && api() && typeof api().update_firearm === 'function'", 10000);
  await waitFor("document.body.textContent.includes('Glock')", 5000);
  const saved = await evaluate(
    "api().update_firearm(1, 'Glock', '19X').then(r => !!(r && r.ok))"
  );
  check("one change is saved before close", saved === true, String(saved));

  const overlay = await evaluate("setBackingUpOverlay(true); getComputedStyle(document.getElementById('backupCloseOverlay')).display");
  check("the Backing up overlay can show", overlay === "flex", overlay);
  await screenshot("close-overlay-theme-1", 0);
  await evaluate("document.body.classList.toggle('light')");
  await screenshot("close-overlay-theme-2", 0);
  await evaluate("document.body.classList.toggle('light'); setBackingUpOverlay(false)");
}
