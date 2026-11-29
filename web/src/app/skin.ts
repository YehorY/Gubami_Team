/**
 * Task 66: the switchable "noir" skin. `?theme=noir` (or `?theme=default`) chooses it, sessionStorage keeps the
 * choice for the tab, and the root element carries `data-skin="noir"`; every rule lives in app/noir.css.
 * SKIN_BOOT runs before the first paint (layout.tsx), so the page never flashes the other skin.
 */
export const SKIN_KEY = "auditclue.skin";

export const SKIN_BOOT = `(function(){try{var q=new URLSearchParams(location.search).get("theme");var k="${SKIN_KEY}";if(q==="noir"||q==="default")sessionStorage.setItem(k,q);if(sessionStorage.getItem(k)==="noir")document.documentElement.setAttribute("data-skin","noir");}catch(e){}})();`;
