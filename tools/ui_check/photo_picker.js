// ui_drive photo-picker scenario. Calls Add photos, which opens the native
// Windows Open dialog. The ui_drive driver answers it itself (the scenario's
// pick_file entry in ui_drive.json): it fills in the fixture's sample image
// and presses Open. The photo must be added to the firearm.

export default async function photoPicker(helpers) {
  const { evaluate, waitFor, check } = helpers;

  await waitFor("typeof api === 'function' && api() && typeof api().add_photos === 'function'", 10000);
  const result = await evaluate("api().add_photos(1).then(r => JSON.stringify(r))");
  const parsed = JSON.parse(result || "{}");
  check("the picker returned a choice", parsed.ok === true && !parsed.cancelled, result);
  check("one photo was added from the picker", Array.isArray(parsed.photos) && parsed.photos.length === 1, result);
}
