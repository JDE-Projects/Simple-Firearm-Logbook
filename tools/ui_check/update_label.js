// ui_drive update-label scenario for Simple Firearm Logbook. At the minimum
// window size, an available update and a fourth menu must still fit in one
// header row without covering the owned counter.

export default async function updateLabel(helpers) {
  const { evaluate, waitFor, check, fixture } = helpers;

  await waitFor("typeof api === 'function' && api() && STATE.startupCheck !== 'pending'", 10000);
  check("the fixture saved the minimum window size", fixture.saved === true, JSON.stringify(fixture));

  const metrics = JSON.parse(await evaluate(
    "(() => {" +
    " const at = menuDefinitions.findIndex(d => d.key === 'help');" +
    " menuDefinitions.splice(at, 0, {key:'pro', label:'Pro', mnemonic:'P', build(){return [{id:'x', label:'X'}];}});" +
    " renderMenuBar();" +
    " UPDATE.result = {update:true, version:'10.10.10', current:'1.0.0'};" +
    " refreshUpdateIndicators();" +
    " const box = el => { const r = el.getBoundingClientRect(); return {left:r.left,right:r.right,top:r.top,bottom:r.bottom,width:r.width}; };" +
    " const label = box($('updateLabel')); const menus = box($('menuBar')); const owned = box($('ownedCounter'));" +
    " return JSON.stringify({outerW:window.outerWidth, winW:document.documentElement.clientWidth," +
    " label, menus, owned, hidden:$('updateLabel').hidden," +
    " labelDisplay:getComputedStyle($('updateLabel')).display});" +
    "})()"
  ));
  const overlaps = (a, b) => a.width > 0 && b.width > 0 && a.left < b.right && a.right > b.left && a.top < b.bottom && a.bottom > b.top;
  const detail = JSON.stringify(metrics);

  check("the update label is visible", !metrics.hidden && metrics.labelDisplay !== "none" && metrics.label.width > 0, detail);
  check("the update label does not overlap the menus or owned counter",
    !overlaps(metrics.label, metrics.menus) && !overlaps(metrics.label, metrics.owned), detail);
  const middle = box => (box.top + box.bottom) / 2;
  check("the update label and menus stay on one header row", Math.abs(middle(metrics.label) - middle(metrics.menus)) <= 4, detail);
  check("the header stays inside the window", Math.max(metrics.label.right, metrics.menus.right, metrics.owned.right) <= metrics.winW, detail);
  check(`the window opened at the minimum width: ${metrics.outerW}`, metrics.outerW <= 1010, detail);
}
