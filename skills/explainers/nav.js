// Page selector for a site of several pages: turns one label on each page into a jump-to-page list.
// A transparent native <select> sits over the label, so phones get the system picker and keyboards work.
// 1. Copy this to the site root and fill PAGES. Load it on every page: <script src="../nav.js" defer></script>
// 2. Mark the label, usually in the top bar: <span data-page-picker>Unit 3</span>
// 3. Style it: .page-pick{position:relative;cursor:pointer} .page-pick::after{content:" \25BE"}
//    .page-pick:focus-within{outline:2px solid;outline-offset:3px}
//    .page-select{position:absolute;inset:0;width:100%;height:100%;opacity:0;cursor:pointer;font-size:16px}
//    .page-pick-caret{cursor:text} .page-pick-caret .page-select{left:auto;width:1.4em}
(() => {
	// Fill from the home page: [group label, [[path from site root, option label], ...]].
	// The first group is the home page. Example:
	const PAGES = [
		["Field map", [["index.html", "Home · all units"]]],
		[
			"Unit 1 · The technical challenge with AI",
			[
				["unit1/ch1.html", "1.1 Making AI go well"],
				["unit1/ch2.html", "1.2 What might success look like?"],
			],
		],
		[
			"Unit 4 · Understanding AI",
			[["unit4/ch1.html", "4.1 How does AI think?"]],
		],
	];

	const root = new URL(".", document.currentScript.src);
	function init() {
		const box = document.querySelector(
			"[data-page-picker], main .eyebrow .box",
		);
		if (!box) return;
		const here = location.pathname.replace(/\/$/, "/index.html");
		const sel = document.createElement("select");
		sel.className = "page-select";
		sel.setAttribute("aria-label", "Jump to page");
		let current = null;
		for (const g of PAGES) {
			const og = document.createElement("optgroup");
			og.label = g[0];
			for (const p of g[1]) {
				const o = new Option(p[1], new URL(p[0], root).href);
				if (new URL(p[0], root).pathname === here) {
					o.selected = true;
					current = o.value;
				}
				og.appendChild(o);
			}
			sel.appendChild(og);
		}
		if (!current) return; // page not in the list: leave the label alone
		sel.addEventListener("change", () => {
			if (sel.value !== current) location.href = sel.value;
		});
		// Back/forward restores the changed value from the bfcache; put it back.
		addEventListener("pageshow", () => {
			sel.value = current;
		});
		box.classList.add("page-pick");
		// Comments mode (annotate.js) comments on selected text, so there only the caret opens the
		// list and the label stays selectable. ponytail: read once at load; toggling comments
		// mid-page keeps the old hit area until reload.
		let annot = /[?&]annotate=(1|true|on)\b/.test(location.search);
		try {
			annot =
				annot ||
				(localStorage.getItem("blogAnnotate") === "1" &&
					!/[?&]annotate=(0|false|off)\b/.test(location.search));
		} catch (e) {}
		if (annot) box.classList.add("page-pick-caret");
		box.appendChild(sel);
	}
	if (document.readyState === "loading")
		document.addEventListener("DOMContentLoaded", init);
	else init();
})();
