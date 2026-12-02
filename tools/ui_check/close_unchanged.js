// ui_drive close-unchanged scenario. Changes nothing; the driver's normal
// close must exit straight away with no new backup.

export default async function closeUnchanged(helpers) {
  const { waitFor, check, evaluate } = helpers;
  await waitFor("typeof api === 'function' && api() && typeof api().list_firearms === 'function'", 10000);
  await waitFor("document.body.textContent.includes('Glock')", 5000);
  const hidden = await evaluate("getComputedStyle(document.getElementById('backupCloseOverlay')).display");
  check("the Backing up overlay is hidden while the app is in use", hidden === "none", hidden);
}
