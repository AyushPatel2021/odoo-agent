// odoo-agent Odoo Lens picker. Run as a bookmarklet on any Odoo 17 to 20 page: hover shows
// the element, a click copies a context pack (versions, page, OWL component chain, template, element, CSS rules,
// computed style) to the clipboard for any AI agent; Esc cancels. Works in the user's own browser; the only call is a
// read-only ir.model.data lookup of xml ids on the page's own Odoo server (xmlidOf).
// OWL 2 (17 / 18) and OWL 3 (19 / 20) both keep a ComponentNode on component.__owl__ with bdom, children and
// component; the root is odoo.__WOWL_DEBUG__.root, set on every load, debug or not (web/static/src/env.js mountComponent,
// legacy/js/public/public_root.js on 17-19 frontend pages). Pack v2: all matching CSS, xpath candidates, QWeb view.
// Click = a short pick, Alt+click = the xpath line (+ the page's identifier lines), Shift+click = the full pack, every
// pick with the identifiers that apply (view, action, record, search, menu path, button, tab, group: idLines);
// Ctrl+click (Cmd on a Mac) = only the bare technical name of what is under the pointer (named). Xpaths follow
// Odoo Studio (web_studio/controllers/keyed_xml_differ.py _get_xpath): a name / id identifier, else the nearest identified
// ancestor + positional steps (like the website editor's data-oe-xpath, base/models/ir_ui_view.py); never text.
(function () {
    if (window.__oaPicker) { window.__oaPicker.stop(); return; }
    // a neutral look that reads on any Odoo theme (light or dark): graphite cards, slate line, white halo.
    // Self-contained: no fonts or files load
    const C = { ink: "#16181D", paper: "#F3F4F6", line: "#475569", mark: "#94A3B8", accent: "#CBD5E1", mute: "rgba(243,244,246,.6)" };
    const MONO = "ui-monospace,SFMono-Regular,Menlo,Consolas,monospace", SERIF = "Georgia,'Times New Roman',serif";
    const Z = "position:fixed;z-index:2147483647;pointer-events:none;";
    const box = document.createElement("div");
    box.style.cssText = Z + `border:1.5px solid ${C.line};background:rgba(71,85,105,.08);border-radius:3px;` +
        "box-shadow:0 0 0 1px rgba(255,255,255,.85),0 0 0 5px rgba(71,85,105,.18);transition:left 60ms,top 60ms,width 60ms,height 60ms";
    for (const [x, y] of [["left", "top"], ["right", "top"], ["left", "bottom"], ["right", "bottom"]]) {
        const m = document.createElement("i");
        m.style.cssText = `position:absolute;${x}:-6px;${y}:-6px;width:9px;height:9px;border-${x}:1.5px solid ${C.mark};` +
            `border-${y}:1.5px solid ${C.mark}`;
        box.append(m);
    }
    const tip = document.createElement("div");
    tip.style.cssText = Z + `background:${C.ink};color:${C.paper};font:11.5px/1.5 ${MONO};padding:4px 9px;` +
        `border:1px solid rgba(203,213,225,.28);border-radius:999px;max-width:60vw;white-space:nowrap;overflow:hidden;` +
        "text-overflow:ellipsis;box-shadow:0 6px 18px rgba(11,11,18,.35)";
    const card = (html, ms) => {
        const d = document.createElement("div");
        d.innerHTML = html;
        d.style.cssText = Z + `right:20px;bottom:20px;min-width:260px;max-width:360px;background:${C.ink};color:${C.paper};` +
            `font:12.5px/1.6 ${MONO};padding:14px 18px 14px 20px;border-radius:12px;border:1px solid rgba(245,240,234,.14);` +
            `border-left:3px solid ${C.accent};box-shadow:0 18px 40px rgba(11,11,18,.45);opacity:0;transform:translateY(10px);` +
            "transition:opacity .25s ease,transform .25s ease";
        document.body.append(d);
        requestAnimationFrame(() => { d.style.opacity = "1"; d.style.transform = "none"; });
        if (ms) setTimeout(() => { d.style.opacity = "0"; d.style.transform = "translateY(10px)"; setTimeout(() => d.remove(), 300); }, ms);
        return d;
    };
    const esc = (v) => String(v).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
    const head = (t) => `<div style="font:700 16px/1.25 ${SERIF};margin-bottom:4px">${t}</div>`;
    const hint = (t) => `<div style="color:${C.mute};font-size:11px;letter-spacing:.04em;margin-top:6px">${t}</div>`;
    document.body.append(box, tip);
    const intro = card(head("Pick an element") + `<div>Point at any part of this Odoo page.</div>` +
        hint(`click: short pick &middot; Alt+click: xpath &middot; Shift+click: full pick &middot; Ctrl+click (Cmd on a Mac): only its technical name &middot; Esc: cancel`) +
        `<div data-oa-msg style="color:#F59E0B;margin-top:6px"></div>`, 0);
    // a word while the picker runs goes in its own card: a second card stacked on it read as clutter
    const say = (t) => { const m = intro.querySelector("[data-oa-msg]"); m.textContent = t; clearTimeout(say.t); say.t = setTimeout(() => { m.textContent = ""; }, 3500); };

    const short = (v, n) => { const s = String(v); return s.length > n ? s.slice(0, n) + "..." : s; };

    function nodeOf(comp) { return comp && comp.__owl__; }
    function topEls(b, depth) {
        // the top-level elements a render tree puts in the page (seen on Odoo 19, OWL 2.8.4): a block (B / Block) has
        // its own el, its children sit inside it; VMulti / VList hold `children`, VToggler / VCatcher one `child`, a
        // ComponentNode its own `bdom`
        if (!b || depth > 15) return [];
        if (b.component && "bdom" in b) return topEls(b.bdom, depth + 1);
        if (b.el && b.el.nodeType === 1) return [b.el];
        const kids = Array.isArray(b.children) ? b.children : b.child ? [b.child] : [];
        return kids.flatMap((c) => topEls(c, depth + 1));
    }
    function holds(node, el) {
        return topEls(node, 0).some((t) => t === el || t.contains(el));
    }
    function chainFor(el) {
        // deepest path of components whose top-level elements contain el
        const root = window.odoo && odoo.__WOWL_DEBUG__ && odoo.__WOWL_DEBUG__.root;
        let node = nodeOf(root), path = [];
        if (node && !holds(node, el)) node = null;   // a website page: the root (MainComponentsContainer) is not it
        while (node) {
            path.push(node);
            node = Object.values(node.children || {}).find((c) => holds(c, el));
        }
        return path.reverse();               // deepest first
    }
    function propsOf(node) {
        const out = {};
        let props = {};
        try { props = node.props || (node.component && node.component.props) || {}; } catch (e) { /* signal props */ }
        for (const k of Object.keys(props).filter((x) => !x.startsWith("\u0001")).slice(0, 25)) {   // OWL 3 bound-handler keys
            let v;
            try { v = props[k]; } catch (e) { continue; }
            if (v === null || ["string", "number", "boolean"].includes(typeof v)) out[k] = short(v, 80);
            else if (typeof v === "function") out[k] = "fn";
            else if (Array.isArray(v)) out[k] = `array(${v.length})`;
            else if (v && v.resModel) out[k] = `record ${v.resModel}${v.resId ? "," + v.resId : ""}`;
            else if (v && typeof v === "object") out[k] = `{${short(Object.keys(v).slice(0, 6).join(", "), 80)}}`;
        }
        return out;
    }
    function components(el) {
        return chainFor(el).slice(0, 8).map((n) => {
            const C = n.component && n.component.constructor;
            const t = (C && C.template) || "";
            return { name: n.componentName || (C && C.name) || "?", template: /^__template__/.test(t) ? "" : t, props: propsOf(n) };
        });
    }
    // the version: odoo.info on the web client; on portal / website pages @web/session (it deletes
    // odoo.__session_info__ once read), set for logged-in users only (web/models/ir_http.py get_frontend_session_info)
    const sess = () => { try { return odoo.loader.modules.get("@web/session").session || {}; } catch (e) { return {}; } };
    const version = () => (window.odoo && ((odoo.info && odoo.info.server_version) || sess().server_version)) || "";
    const major = () => parseInt(String(version() || "0").replace(/^saas~/, ""), 10);
    function page() {
        const out = { url: location.href };
        try {
            out.odoo = version();
            out.owl = (window.owl && owl.__info__ && owl.__info__.version) || "";
            const ctl = odoo.__WOWL_DEBUG__.root.env.services.action.currentController;
            if (ctl) {
                // a window action loaded by id has no xml_id: read it (xmlidOf, cached), the id until it lands
                out.action = short((ctl.action && (ctl.action.xml_id || xmlidOf("ir.actions.%", ctl.action.id) || ctl.action.id)) || "", 80);
                out.model = (ctl.action && ctl.action.res_model) || (ctl.props && ctl.props.resModel) || "";
                out.view = (ctl.view && ctl.view.type) || (ctl.props && ctl.props.type) || "";
                out.view_id = (ctl.props && ctl.props.viewId) || "";
                out.record = (ctl.props && ctl.props.resId) || (ctl.currentState && ctl.currentState.resId) || "";
            }
        } catch (e) { /* not a backend page */ }
        const h = document.documentElement.dataset;              // website / portal pages (website_templates.xml)
        if (h.mainObject) out.main_object = h.mainObject;
        if (h.viewXmlid) out.view_xmlid = h.viewXmlid;
        // Odoo 20 tags <body> with the response template for every visitor: ' o_' + xml id ('.' -> '_') or o_id_<view id>
        // (portal/views/portal_templates.xml frontend_layout)
        out.body_class = document.body.className;
        const vid = /o_id_(\d+)/.exec(out.body_class);
        if (vid) out.view_id = vid[1];
        // the template of a frontend page: data-view-xmlid (editors), else on 20 the body class (o_ + xml id with
        // '.' -> '_', module / name split guessed: the tool side checks it), else none on 17-19 for visitors
        const tcls = out.body_class.split(/\s+/).find((c) => /^o_[a-z0-9]+_[a-z0-9_]+$/.test(c) &&
            !/^o_(id|website_url|lazy_js|connected_user|rtl|web_client|portal$)/.test(c));
        out.template = h.viewXmlid || (tcls ? `${tguess(tcls.slice(2))} (guess from body class ${tcls})` :
            vid ? `view id ${vid[1]} (body class o_id_${vid[1]})` : "");
        // no Odoo at all (a static HTML prototype opened from file://): no source, template or inherit to give
        // (a saved Odoo page keeps its markers: an o_ body class, data-main-object, the portal / web client roots)
        const marked = tcls || vid || h.mainObject || h.viewXmlid ||
            document.querySelector(".o_web_client, .o_action_manager, .o_portal, [data-oe-model], [class^='o_'], [class*=' o_']");
        out.kind = !window.odoo && !out.odoo && !marked ? "static" :
            document.querySelector(".o_web_client, .o_action_manager") ? "backend" :
            (/^\/my(\/|$)/.test(location.pathname) || document.querySelector(".o_portal")) ? "portal" :
            h.websiteId ? "website" : "frontend";
        return out;
    }
    function tguess(x) {
        // portal_portal_my_details -> portal.portal_my_details: the split whose name repeats the module, else the first _
        const parts = x.split("_");
        for (let k = 1; k < parts.length; k++) {
            const mod = parts.slice(0, k).join("_"), name = parts.slice(k).join("_");
            if (name.startsWith(mod + "_")) return `${mod}.${name}`;
        }
        return `${parts[0]}.${parts.slice(1).join("_")}`;
    }
    function spec(sel) {
        // ponytail: regex specificity (ids, classes / attributes / pseudo-classes, tags); :not() / :is() count their
        // own name too and :where() is not zeroed. Good enough to order Odoo's rules; exact needs a selector parser
        const s = sel.replace(/\[[^\]]*\]/g, ".a").replace(/::[\w-]+/g, " x");
        return [(s.match(/#[\w-]+/g) || []).length, (s.match(/\.[\w-]+|:[\w-]+/g) || []).length,
                (s.match(/(^|[\s>+~(])[a-zA-Z][\w-]*/g) || []).length];
    }
    function cssRules(el) {
        // every rule of every readable stylesheet that matches el now (media queries that apply, no :hover / :focus
        // states), in cascade order (specificity, then document order: last wins), deduped (screen + print bundle)
        const hits = [], unreadable = [];
        let order = 0;
        for (const sheet of Array.from(document.styleSheets)) {
            if (sheet.disabled || (sheet.media && sheet.media.mediaText && !matchMedia(sheet.media.mediaText).matches)) continue;
            let rules;
            // a cross-origin sheet cannot be read; web fonts (@font-face only) are not worth a note
            try { rules = sheet.cssRules; } catch (e) { if (!/\/\/fonts\.(googleapis|gstatic)\.com\//.test(sheet.href)) unreadable.push(sheet.href); continue; }
            const src = sheet.href ? sheet.href.split("/").pop().split("?")[0].replace(/(\.min)?\.css$/, "") : "inline <style>";
            const walk = (list, ctx) => {
                for (const r of Array.from(list || [])) {
                    if (r.selectorText) {
                        const parts = r.selectorText.split(/,(?![^(]*\))/).map((x) => x.trim()).filter((x) => {
                            try { return !/:(hover|focus|focus-within|focus-visible|active|visited)\b/.test(x) && el.matches(x); }
                            catch (e) { return false; }                // a selector the browser cannot match
                        });
                        if (!parts.length) continue;
                        // empty longhands of a shorthand (border-top-color: ;) say nothing; long values trimmed
                        const css = r.style.cssText.split(/;(?![^(]*\))/).map((x) => x.trim()).filter((x) => x && !/:\s*$/.test(x))
                            .map((x) => short(x, 140)).join("; ");
                        if (!css) continue;
                        const sp = parts.map(spec).sort((a, b) => b[0] - a[0] || b[1] - a[1] || b[2] - a[2])[0];
                        hits.push({ sel: short(parts.join(", "), 160), css: short(css, 600), src: src + ctx, sp, order: order++ });
                    } else if (r.cssRules) {                            // @media / @supports / @layer / @container
                        if (r.media && r.media.mediaText && !matchMedia(r.media.mediaText).matches) continue;
                        const c = r.conditionText ? ` @media ${r.conditionText}` : r.name ? ` @layer ${r.name}` : "";
                        walk(r.cssRules, ctx + (r.constructor.name === "CSSMediaRule" ? c : r.name ? c : ""));
                    }
                }
            };
            walk(rules, "");
        }
        hits.sort((a, b) => a.sp[0] - b.sp[0] || a.sp[1] - b.sp[1] || a.sp[2] - b.sp[2] || a.order - b.order);
        const seen = new Set(), uniq = [];
        for (let i = hits.length - 1; i >= 0; i--) {                    // keep the later copy of a repeated rule
            const k = hits[i].sel + "|" + hits[i].css;
            if (!seen.has(k)) { seen.add(k); uniq.unshift(hits[i]); }
        }
        // page-wide rules (*, :root, bare tags / attributes: no class or id in any part) are the reboot, the same on every
        // element: left out. One-class Bootstrap utilities (.me-1, .text-nowrap): one `utilities:` line. The rest in full
        const wide = uniq.filter((h) => !/[.#]/.test(h.sel));
        const util = uniq.filter((h) => /^\.[\w-]+$/.test(h.sel) && UTIL.test(h.sel.slice(1)));
        const own = uniq.filter((h) => !wide.includes(h) && !util.includes(h));
        const MAX = 60, shown = own.slice(-MAX);                        // cut the lowest-priority ones first
        return { matched: uniq.length, cut: own.length - shown.length, wide: wide.length, nutil: util.length, unreadable: unreadable.filter(Boolean),
                 lines: shown.map((h) => `${h.sel} { ${h.css} } (${h.src})`),
                 utilities: short(util.map((h) => `${h.sel} { ${h.css} }`).join("; "), 400) };
    }
    function computed(el) {
        const s = getComputedStyle(el), out = {}, flexy = (d) => /flex|grid/.test(d);
        const parentDisplay = el.parentElement ? getComputedStyle(el.parentElement).display : "";
        const keys = ["display", "position", "width", "height", "margin", "padding", "box-sizing", "font-family", "font-size",
            "font-weight", "line-height", "color", "background-color", "background-image", "border-width", "border-style",
            "border-color", "border-radius", "opacity", "overflow", "z-index"];
        if (s.position !== "static") keys.push("top", "right", "bottom", "left");
        if (flexy(s.display)) keys.push("flex-direction", "flex-wrap", "justify-content", "align-items", "gap",
            "grid-template-columns", "grid-template-rows");
        if (flexy(parentDisplay)) keys.push("flex", "align-self", "order", "grid-column", "grid-row");
        const DEF = /^(0px|normal|none|auto|visible|static|row|nowrap|1|0|0px none|0 1 auto|rgba\(0, 0, 0, 0\)|content-box)$/;
        for (const k of keys) {
            const v = s.getPropertyValue(k);
            if (v && (!DEF.test(v) || k === "display")) out[k] = short(v, 120);
        }
        if (!/^(flex|grid|inline-flex|inline-grid)$/.test(s.display)) delete out["flex-wrap"];
        if (out["border-style"] === undefined) { delete out["border-width"]; delete out["border-color"]; }
        return out;
    }
    // the first column of a one2many must not pick the whole one2many: a stacked list column (column group,
    // list_renderer.xml) marks each of its fields `div.o_column_group_field[data-field-name]`, and its <td> name is the
    // group's, which can be empty. The field under the pointer wins; a click on the cell padding takes its first field
    const CELL = ".o_field_widget[name], .o_column_group_field[data-field-name], th[data-name], td[name]";
    function columnOf(td) {
        // a list cell's column, from the list renderer: data-column-id is its id (list_arch_parser.js `column_N`);
        // newer 20 builds put no field name on plain formatted cells, the column still knows it
        const id = td && td.dataset.columnId;
        if (!id) return null;
        for (const n of chainFor(td)) {
            let cols = null;
            try {
                const c = n.component;
                cols = c && (c.allColumns || c.columns || (c.props && c.props.archInfo && c.props.archInfo.columns));
            } catch (e) { /* not a list */ }
            const col = Array.isArray(cols) && cols.find((x) => x && x.id === id);
            if (col) {
                // the stacked fields as the renderer drew them for THIS line (invisible ones left out)
                try {
                    const r = n.component, tr = td.closest("[data-id]");
                    const rec = tr && r.props && r.props.list && r.props.list.records.find((x) => x.id === tr.dataset.id);
                    if (col.type === "column_group" && rec && r.getVisibleColumnGroupFields) {
                        return Object.assign({}, col, { fields: r.getVisibleColumnGroupFields(col, rec) });
                    }
                } catch (e) { /* older renderer */ }
                return col;
            }
        }
        return null;
    }
    function fieldComponentName(node) {
        // the Field component rendered INSIDE node (never one around it: the x2many itself is a Field too)
        for (const n of chainFor(node)) {
            const els = topEls(n, 0);
            if (!els.length || !els.every((e) => node.contains(e))) break;
            try {
                const c = n.component;
                if (c && c.constructor && c.constructor.name === "Field" && c.props && c.props.name) return c.props.name;
            } catch (e) { /* signal props */ }
        }
        return "";
    }
    function columnNode(el, col) {
        // does the view hold a <column name="..."> for this group (the inherit anchor)? The renderer's column name is
        // name attr OR the first field's name, so only the arch can tell (<column name="price_unit"> holds price_unit)
        const doc = archOf(el);
        return !!(doc && col && col.name && all(doc, `column[name="${q(col.name)}"]`).length);
    }
    function headerColumn(th) {
        // a list header cell: the header row is [selector] + one <th> per renderer column, in order, + [open form]
        // + [actions] (list_renderer.xml thead); column group headers carry no name, so the position decides. A header
        // that does carry data-name must agree with the column found, or the lookup is not trusted
        const row = th.parentElement;
        const ths = [...row.children].filter((c) => !c.matches(".o_list_record_selector, .o_list_open_form_view, .o_list_actions_header"));
        const pos = ths.indexOf(th);
        if (pos < 0) return null;
        for (const n of chainFor(th)) {
            let cols = null;
            try { cols = n.component && n.component.columns; } catch (e) { /* not a list */ }
            if (!Array.isArray(cols) || cols.length !== ths.length) continue;
            const col = cols[pos];
            if (col && (!th.dataset.name || col.name === th.dataset.name)) return col;
        }
        return null;
    }
    function target(el) {
        // what the pointer is on: {node, name, tag: field | column | button | widget}. The named field widget under
        // the pointer first; in a list cell its column decides: one field of a stacked column (column group: by its
        // data-field-name, its Field component, else its place in the group), the group itself (<column name=...>),
        // a button of a button column, a <widget> column, or the cell's field
        // any list cell: by its column id first (its tag or classes may change between builds), else the classic td
        const head = el.closest("thead th");
        if (head) {                                     // the column title was clicked
            const col = headerColumn(head);
            if (col && col.type === "column_group") {
                const fields = col.fields || [];
                return columnNode(head, col) ? { node: head, name: col.name, tag: "column" }
                    : { node: head, name: (fields[0] || {}).name || "", tag: "field" };
            }
            if (col && col.type === "widget") return { node: head, name: col.name || (col.widget || ""), tag: "widget" };
            if (col && col.name) return { node: head, name: col.name, tag: "field" };
            if (head.dataset.name) return { node: head, name: head.dataset.name, tag: "field" };
            return null;
        }
        const td = el.closest("[data-column-id]") || el.closest("td.o_data_cell");
        const fw = el.closest(".o_field_widget[name]");
        if (fw && (!td || td.contains(fw))) return { node: fw, name: fw.getAttribute("name"), tag: "field" };
        if (td) {
            const col = columnOf(td);
            if (col && col.type === "column_group") {
                const div = el.closest(".o_column_group_field");
                const fields = col.fields || [];
                const pos = div ? [...td.querySelectorAll(".o_column_group_field")].indexOf(div) : -1;
                const name = div && (div.dataset.fieldName || fieldComponentName(div) || (fields[pos] || {}).name);
                // the <column name="..."> node is what an inherit anchors on (before / after / inside the whole stacked
                // column), so it comes first; the field clicked inside it is the next xpath
                const group = columnNode(td, col) ? col.name : "";
                if (name) return { node: div, name, tag: "field", group };
                return group ? { node: td, name: group, tag: "column" } : { node: td, name: (fields[0] || {}).name || "", tag: "field" };
            }
            if (col && col.type === "button_group") {
                const b = el.closest("button[name]") || td.querySelector("button[name]");
                return b ? { node: b, name: b.getAttribute("name"), tag: "button" } : null;
            }
            const inner = td.querySelector("[data-field-name]");
            const name = td.getAttribute("name") || (inner && inner.dataset.fieldName) || (col && col.name) || "";
            if (name) return { node: td, name, tag: col && col.type === "widget" ? "widget" : "field" };
            // a cell with no name and no column id (a <widget> column on 20): the header cell at the same place
            const tr = td.parentElement, hr = td.closest("table") && td.closest("table").querySelector("thead tr");
            const th = hr && tr && hr.children[[...tr.children].indexOf(td)];
            const h = th && th.matches("th") ? target(th) : null;
            return h ? Object.assign({}, h, { node: td }) : null;
        }
        const w = el.closest(CELL);
        return w ? { node: w, name: w.getAttribute("name") || w.dataset.name || w.dataset.fieldName || "", tag: "field" } : null;
    }
    const nameOf = (n) => n && (n.getAttribute("name") || n.dataset.name || n.dataset.fieldName || "");
    function fieldAt(el) {
        // the field a click or the pointer is on: a field widget or list column (target), or a form label's field:
        // label for= the input inside the widget, else the widget in the next cell of the label's row
        const t = target(el);
        if (t && t.tag === "field" && t.name) return t;
        const lab = el.closest("label[for]");
        const input = lab && document.getElementById(lab.getAttribute("for"));
        let fw = input && input.closest(".o_field_widget[name]");
        // a read-only field has no input with that id: the label's for= is the field name and a number (form_label.xml
        // t-att-for="props.id", partner_id_0 on 17 to 20)
        const nm = lab && (lab.getAttribute("for") || "").replace(/_\d+$/, "");
        if (!fw && nm) fw = (lab.closest(".o_form_sheet, .o_form_view, form") || document).querySelector(`.o_field_widget[name="${CSS.escape(nm)}"]`);
        if (!fw) {
            const cell = el.closest(".o_wrap_label, .o_td_label");
            const next = cell && cell.nextElementSibling;
            fw = next && (next.matches(".o_field_widget[name]") ? next : next.querySelector(".o_field_widget[name]"));
        }
        return fw ? { node: fw, name: fw.getAttribute("name"), tag: "field" } : null;
    }
    function fieldOf(el) {
        // a backend field (o_field_widget / a list column) or, on a website page, the building block (data-name)
        const t = target(el);
        if (t && t.name && t.tag === "field") {
            const widget = Array.from(t.node.classList).find((c) => c.startsWith("o_field_") && c !== "o_field_widget" && c !== "o_field_cell") || "";
            return `${t.name}` + (widget ? ` (${widget.replace("o_field_", "")} widget)` : "");
        }
        if (t && t.name) return "";                     // a column group, a button, a widget: the xpath names it
        const b = el.closest("[data-snippet], section[data-name], [data-name]");
        return b ? `block ${b.dataset.snippet || b.dataset.name}` : "";
    }
    const STABLE = /^(o_|oe_|s_|o-)/;
    const goodId = (id) => id && !/\d{2,}|_\d+$|[:\s]/.test(id);     // generated ids (partner_id_0, o_field_input_12) do not anchor
    function step(n) {
        const cls = Array.from(n.classList), st = cls.filter((c) => STABLE.test(c));
        return n.tagName.toLowerCase() + (n.id ? "#" + n.id : "") + (st.length ? st : cls).slice(0, 2).map((c) => "." + c).join("");
    }
    function pathOf(el) {
        // body down to el, each step with its id and two classes (Odoo's own first); long paths keep the last 14
        const parts = [];
        for (let n = el; n && n !== document.documentElement; n = n.parentElement) parts.unshift(step(n));
        return (parts.length > 14 ? "... > " + parts.slice(-14).join(" > ") : parts.join(" > "));
    }
    function anchorOf(el) {
        for (let n = el; n && n !== document.body; n = n.parentElement) {
            if (goodId(n.id) || Array.from(n.classList).some((c) => STABLE.test(c))) return n;
        }
        return null;
    }
    function dataOe(el) {
        const n = el.closest("[data-oe-model], [data-oe-id], [data-oe-xpath], [data-oe-field]");
        if (!n) return "";
        const a = Array.from(n.attributes).filter((x) => x.name.startsWith("data-oe-")).map((x) => `${x.name}=${short(x.value, 80)}`);
        return a.join(" ") + (n === el ? "" : ` (on ${step(n)})`);
    }
    function recordOf(el) {
        // the record the element shows: data-res-model / data-oe-model on it, around it, or just inside it
        const near = el.closest("[data-res-model][data-res-id], [data-oe-model][data-oe-id]") ||
            el.querySelector("[data-res-model][data-res-id], [data-oe-model][data-oe-id]");
        if (!near) return "";
        const d = near.dataset;
        return `${d.resModel || d.oeModel} ${d.resId || d.oeId}` + (d.oeField ? ` field ${d.oeField}` : "");
    }
    const lit = (v) => (String(v).includes("'") ? `"${v}"` : `'${v}'`);
    // Bootstrap utilities say nothing about where an element comes from: never an xpath, collapsed in the full pack
    const UTIL = /^(d|p|m|px|py|mx|my|pt|pb|ps|pe|mt|mb|ms|me|w|h|mw|mh|vw|vh|g|gx|gy|col|row-cols|text|bg|fw|fs|fst|align|justify|flex|gap|order|border|rounded|shadow|position|top|bottom|start|end|translate|overflow|small|lh|cursor|opacity|z|user-select|pe|float|link|ratio|object-fit|visually)-|^(row|col|small|active|show|fade|collapse|shadow|border|rounded|container|container-fluid|clearfix|visually-hidden|text-truncate|text-nowrap|text-break)$/;
    const odooCls = (n) => Array.from(n.classList).filter((c) => STABLE.test(c));
    function posFrom(anc, el) {
        // positional steps from anc down to el, each tag[n] (n = same-tag elements before it + 1), the way the website
        // editor's data-oe-xpath and Studio's _get_node_xpath count
        const steps = [];
        for (let n = el; n && n !== anc; n = n.parentElement) {
            let k = 1;
            for (let s = n.previousElementSibling; s; s = s.previousElementSibling) if (s.tagName === n.tagName) k++;
            steps.unshift(`${n.tagName.toLowerCase()}[${k}]`);
        }
        return steps.join("/");
    }
    // a group needs an xpath and a field shown twice must not get the bare //field xpath, so backend xpaths come
    // from the view arch itself. The form keeps its final arch in the client (archInfo.xmlDoc) and stamps every
    // <field> with field_id="name_N" (web/views/form/form_arch_parser.js); inputs and labels carry the same id
    // (form_label.xml for=props.id). A field maps to its node by that id; a group, page or sheet to the common ancestor
    // of the fields it shows. The xpath is then written the way Studio writes it (web_studio keyed_xml_differ.py
    // _get_xpath): //tag[@id|name|for] when unique in the arch, else steps /tag[@name='x'][k] / tag[k]
    const IDS = ["id", "name", "for"];
    const archEl = (d) => d && (d.nodeType === 9 ? d.documentElement : d.nodeType === 1 ? d : null);
    function archOf(el) {
        // the outermost archInfo on the way up (the form, also for a field inside an x2many)
        let hit = null;
        for (const n of chainFor(el)) {
            let p = null;
            try { p = n.props || (n.component && n.component.props); } catch (e) { /* signal props */ }
            const d = p && p.archInfo && archEl(p.archInfo.xmlDoc);
            if (d) hit = d;
        }
        return hit;
    }
    const q = (v) => String(v).replace(/["\\]/g, "\\$&");
    const all = (doc, sel) => { try { return [...(doc.matches(sel) ? [doc] : []), ...doc.querySelectorAll(sel)]; } catch (e) { return []; } };
    const byFid = (doc, id) => all(doc, `field[field_id="${q(id)}"]`)[0] || null;
    function fidOf(w) {
        // a field widget's own id: the Field component's props.id (every field has one, read-only ones too)
        for (const n of chainFor(w)) {
            let p = null;
            try { p = n.props || (n.component && n.component.props); } catch (e) { /* signal props */ }
            if (p && p.id && p.name && p.record && n.component && n.component.constructor.name === "Field") return p.id;
        }
        return "";
    }
    function fidsIn(dom) {
        // the field ids a piece of the page shows: its Field components, inputs (id) and labels (for)
        const out = [];
        const top = (f) => !f.parentElement.closest(".o_field_widget[name]") || f.parentElement.closest(".o_field_widget[name]") === dom;
        for (const f of [dom, ...dom.querySelectorAll(".o_field_widget[name]")]) if (f.matches(".o_field_widget[name]") && top(f)) out.push(fidOf(f));
        for (const n of [dom, ...dom.querySelectorAll("[id], label[for]")]) out.push(n.getAttribute("for") || n.id);
        return out.filter(Boolean);
    }
    function lca(nodes) {
        let a = nodes[0];
        while (a && !nodes.every((n) => a.contains(n))) a = a.parentElement;
        return a;
    }
    // a piece of the page -> the arch node it is compiled from (form_compiler.js: group -> InnerGroup / OuterGroup,
    // notebook -> Notebook, page -> its pane, header -> the status bar, sheet -> .o_form_sheet)
    const BOXES = [[".o_form_statusbar", (n) => n.tagName === "header"],
        [".oe_button_box", (n) => /\boe_button_box\b/.test(n.getAttribute("class") || "")],
        [".oe_title", (n) => /\boe_title\b/.test(n.getAttribute("class") || "")],
        [".o_inner_group, .o_group", (n) => n.tagName === "group"],
        [".o_setting_box, .o_setting", (n) => n.tagName === "setting"],
        [".tab-pane", (n) => n.tagName === "page"], [".o_notebook", (n) => n.tagName === "notebook"],
        [".o_form_sheet", (n) => n.tagName === "sheet"]];
    function archNode(el, doc) {
        // null = not mapped (a row of an x2many list, a button or field whose name the arch has twice and the page
        // gives no id for): the old guesses below take over
        if (el.closest(".o_field_widget[name] .o_list_renderer, .o_field_widget[name] .o_kanban_renderer")) return null;
        const w = el.closest(".o_field_widget[name], label.o_form_label[for], .o_wrap_label");
        if (w) {                                     // a field: its widget, its label or the label cell
            const n = fidsIn(w).map((id) => byFid(doc, id)).find(Boolean);
            const name = w.getAttribute("name"), same = name ? all(doc, `field[name="${q(name)}"]`) : [];
            return n || (same.length === 1 ? same[0] : null);
        }
        const tab = el.closest(".o_notebook_headers [name]");
        if (tab) return all(doc, `page[name="${q(tab.getAttribute("name"))}"]`)[0] || null;
        const btn = el.closest("button[name]");
        if (btn) {
            const bs = all(doc, `button[name="${q(btn.getAttribute("name"))}"]`);
            return bs.length === 1 ? bs[0] : null;
        }
        for (let d = el; d && !d.classList.contains("o_form_renderer"); d = d.parentElement) {
            const kind = BOXES.find(([sel]) => d.matches(sel));
            if (kind) return boxNode(d, kind[1], doc) || (d.matches(".o_inner_group, .o_group") ? emptyGroup(d, doc) : null);
        }
        return null;
    }
    function boxNode(d, isIt, doc) {
        // the arch node of a box: the common ancestor of the fields and buttons it shows, up to the right tag
        const nodes = fidsIn(d).map((id) => byFid(doc, id)).filter(Boolean);
        for (const b of d.querySelectorAll("button[name]")) {
            // a group of buttons only: a name the arch has once, or only in one parent (a button per state)
            const bs = all(doc, `button[name="${q(b.getAttribute("name"))}"]`);
            if (bs.length && bs.every((x) => x.parentElement === bs[0].parentElement)) nodes.push(bs[0]);
        }
        for (let a = nodes.length ? lca(nodes) : null; a; a = a.parentElement) if (isIt(a)) return a;
        return null;
    }
    function emptyGroup(d, doc) {
        // a group that shows no field (<group name="purchase"/>, where modules add theirs): the groups before and
        // after it map by their fields; the one arch <group> between those two is it (never by its title)
        const isGroup = (n) => n.tagName === "group";
        const near = (dir) => {
            for (let s = d[dir]; s; s = s[dir]) if (s.matches(".o_inner_group, .o_group")) { const n = boxNode(s, isGroup, doc); if (n) return n; }
            return null;
        };
        const prev = near("previousElementSibling"), next = near("nextElementSibling");
        const parent = (prev || next) && (prev || next).parentElement;
        if (!parent || (prev && next && prev.parentElement !== next.parentElement)) return null;
        const kids = [...parent.children], from = prev ? kids.indexOf(prev) + 1 : 0, to = next ? kids.indexOf(next) : kids.length;
        const between = kids.slice(from, to).filter(isGroup);
        return between.length === 1 ? between[0] : null;
    }
    function uniq(doc, n) {
        // Studio's descendants form: //tag[@attr='value'] when exactly one node of the arch has it
        for (const a of IDS) {
            const v = n.getAttribute(a);
            if (v && all(doc, `${n.tagName}[${a}="${q(v)}"]`).length === 1) return `//${n.tagName}[@${a}=${lit(v)}]`;
        }
        return "";
    }
    function stepOf(n) {
        // Studio's _get_node_xpath: the tag, its first identifier, [k] when an earlier sibling has the same of both
        const a = IDS.find((x) => n.hasAttribute(x));
        let k = 1;
        const same = (s) => s.tagName === n.tagName && (!a || s.getAttribute(a) === n.getAttribute(a));
        for (let s = n.previousElementSibling; s; s = s.previousElementSibling) if (same(s)) k++;
        let later = false;                           // the first of several: [1] says so (Odoo takes the first match)
        for (let s = n.nextElementSibling; s && !later; s = s.nextElementSibling) later = same(s);
        return `/${n.tagName}` + (a ? `[@${a}=${lit(n.getAttribute(a))}]` : "") + (k > 1 || later ? `[${k}]` : "");
    }
    function byField(doc, node) {
        // a node with no name by a field of its own (//field[@name='partner_id']/..): one that is the arch's first of
        // that name (an xpath takes its first match), a visible one first
        const fs = [...node.children].filter((c) => c.tagName === "field" && c.getAttribute("name"));
        const first = (c) => all(doc, `field[name="${q(c.getAttribute("name"))}"]`)[0] === c;
        const f = fs.find((c) => first(c) && !/^(1|true)$/i.test(c.getAttribute("invisible") || "")) || fs.find(first);
        return f ? `//field[@name=${lit(f.getAttribute("name"))}]/..` : "";
    }
    function archXpaths(doc, node) {
        // best first: the node's own unique identifier; the nearest uniquely identified ancestor + steps (survives other
        // modules adding nodes higher up); Studio's full path from the root
        const out = [uniq(doc, node)];
        let steps = stepOf(node);
        for (let n = node.parentElement; n && n !== doc.parentNode; n = n.parentElement) {
            const u = uniq(doc, n);
            if (u) { out.push(u + steps); break; }
            steps = stepOf(n) + steps;
        }
        let abs = "";
        for (let n = node; n && n.nodeType === 1; n = n.parentElement) abs = stepOf(n) + abs;
        out.push(abs);
        return out.filter((x, i) => x && out.indexOf(x) === i);
    }
    function archTag(node) {
        // the node's opening tag as the arch has it, without the client's own field_id
        const a = Array.from(node.attributes).filter((x) => x.name !== "field_id").map((x) => `${x.name}="${short(x.value, 60)}"`);
        return short(`<${node.tagName}${a.length ? " " + a.join(" ") : ""}>`, 220);
    }
    // a record's xml id: one read-only ir.model.data search_read through the page's own session (the orm service,
    // else /web/dataset/call_kw), cached; "" until it answers or when it fails (no access: the id is used instead).
    // A click waits for the ones in flight (1.5 s at most) before it copies. model "ir.actions.%": any action type
    // (they share one id sequence)
    const XMLID = {}, PEND = new Set();
    function rpc(model, method, args, kwargs) {
        const env = env0();
        if (env && env.services && env.services.orm) return env.services.orm.call(model, method, args, kwargs);
        return fetch("/web/dataset/call_kw", { method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ jsonrpc: "2.0", method: "call", params: { model, method, args, kwargs } }) })
            .then((r) => r.json()).then((r) => { if (r.error) throw r.error; return r.result; });
    }
    function xmlidOf(model, id) {
        const k = model + "," + id;
        if (!(k in XMLID) && id) {
            XMLID[k] = "";
            const dom = [["model", model.endsWith("%") ? "=like" : "=", model], ["res_id", "=", +id]];
            const pr = Promise.resolve().then(() => rpc("ir.model.data", "search_read", [dom], { fields: ["module", "name"], limit: 1 }))
                .then((r) => { if (r && r[0]) XMLID[k] = `${r[0].module}.${r[0].name}`; }, () => {})
                .then(() => PEND.delete(pr));
            PEND.add(pr);
        }
        return XMLID[k] || "";
    }
    // run fn now when no xml id is in flight (a plain page: the copy stays inside the click), else once they land
    const settle = (fn) => (PEND.size ? Promise.race([Promise.all([...PEND]), new Promise((r) => setTimeout(r, 1500))]).then(fn) : fn());
    // the view's xml id: env.config.viewId (web/views/view.js, 17 to 20)
    function viewOf(el) {
        for (const n of chainFor(el)) {
            try {
                const env = n.component && n.component.env, c = env && env.config;
                if (c && c.viewId) return { id: c.viewId, xmlid: xmlidOf("ir.ui.view", c.viewId), type: c.viewType || "" };
            } catch (e) { /* signal props */ }
        }
        return null;
    }
    function xpaths(el, P) {
        // candidate xpaths, best first, Studio order: (a) the element's own name / id, (b) the nearest identified
        // ancestor + positional steps, (c) hasclass() of an Odoo / module class (o_ oe_ o- s_), never a Bootstrap one.
        // Never text, @string or a label (translated). Backend ones address the view arch (the DOM is compiled from it,
        // so DOM positions do not map: the nearest named node instead), frontend ones the QWeb template. Not tested
        // here: `odoo-agent pick` tests them on the final arch
        const out = [], add = (x) => { if (x && !out.includes(x)) out.push(x); };
        if (P.kind === "backend") {
            const fname = nameOf;
            const t = target(el), f = t && t.node;
            const outer = f && f.parentElement && f.parentElement.closest(".o_field_x2many, .o_field_one2many, .o_field_many2many");
            const outerF = outer && outer.closest(".o_field_widget[name]");
            const pre = outerF && outerF !== f ? `//field[@name=${lit(fname(outerF))}]` : "";
            const tab = el.closest(".o_notebook_headers [name]");
            const btn = !tab && el.closest("button[name], a.btn[name], a[type][name]");
            const lab = el.closest("label.o_form_label[for], label[for]");
            const set = el.closest(".o_setting_box[id]");
            if (el.closest(".o-mail-Form-chatter, .o-mail-ChatterContainer, .o-mail-Chatter, .oe_chatter")) {
                return [major() >= 18 ? "//chatter" : "//div[hasclass('oe_chatter')]"];    // the arch holds one node
            }
            const doc = archOf(el), node = doc && archNode(el, doc);
            if (node) {
                P.arch_node = archTag(node);
                const xs = archXpaths(doc, node);
                if (/\[\d+\]/.test(xs[0])) P.arch_note = "positions are counted in the view as this user sees it (nodes of " +
                    "groups the user lacks are not there): odoo_pick checks them on the source";
                return xs;
            }
            if (tab) add(`//page[@name=${lit(tab.getAttribute("name"))}]`);
            if (t && t.group) add(`${pre}//column[@name=${lit(t.group)}]`);
            if (t && t.name && t.tag !== "field") add(`${pre}//${t.tag}[@name=${lit(t.name)}]`);
            else if (btn && !t) add(`//button[@name=${lit(btn.getAttribute("name"))}]`);
            if (t && t.name && t.tag === "field") add(`${pre}//field[@name=${lit(t.name)}]`);
            if (lab) {
                const n = lab.getAttribute("for").replace(/_\d+$/, "");
                add(`//field[@name=${lit(n)}]`); add(`//label[@for=${lit(n)}]`);
            }
            if (set && goodId(set.id)) add(`//setting[@id=${lit(set.id)}]`);
            const pane = el.closest(".o_notebook .tab-pane");
            const active = pane && pane.closest(".o_notebook").querySelector(".o_notebook_headers .active[name], .o_notebook_headers .nav-link.active");
            if (active && active.getAttribute("name")) add(`//page[@name=${lit(active.getAttribute("name"))}]`);
            if (el.closest(".o_form_statusbar")) add("//header");
            for (let n = el; n && !n.classList.contains("o_form_renderer") && n !== document.body; n = n.parentElement) {
                const c = Array.from(n.classList).find((x) => /^oe_/.test(x) && x !== "oe_chatter");
                if (c) { add(`//${n.tagName.toLowerCase()}[hasclass(${lit(c)})]`); break; }
            }
            if (el.closest(".o_form_sheet")) add("//sheet");
            return out;
        }
        const tag = el.tagName.toLowerCase();
        const own = goodId(el.id) ? `${tag}[@id=${lit(el.id)}]` : el.getAttribute("name") ? `${tag}[@name=${lit(el.getAttribute("name"))}]` : "";
        let anc = null;                              // the nearest ancestor with an id or a name (Studio's identifiers)
        for (let n = el.parentElement; n && n !== document.body; n = n.parentElement) {
            if ((goodId(n.id) && n.id !== "wrapwrap") || n.getAttribute("name")) { anc = n; break; }
        }
        const A = anc ? `//${anc.tagName.toLowerCase()}[${goodId(anc.id) ? "@id=" + lit(anc.id) : "@name=" + lit(anc.getAttribute("name"))}]` : "";
        if (own) {                                   // unique on the page: alone, else under the anchor
            const sel = goodId(el.id) ? `${tag}[id="${el.id}"]` : `${tag}[name="${el.getAttribute("name")}"]`;
            let one = false;
            try { one = document.querySelectorAll(sel).length === 1; } catch (e) { /* odd characters */ }
            if (one || !A) add("//" + own);
            if (A) add(A + "//" + own);
        }
        // the anchor + DOM positions (any visitor; <t> wrappers do not render: the tool side counts through them), then
        // the website editor's own path of el (editors only: positions in its template, counted by the server)
        if (A) add(`${A}/${posFrom(anc, el)}`);
        if (el.dataset.oeXpath) add(el.dataset.oeXpath);
        const c = odooCls(el)[0];
        if (c) { if (A) add(`${A}//${tag}[hasclass(${lit(c)})]`); add(`//${tag}[hasclass(${lit(c)})]`); }
        if (!anc) add(`/${posFrom(document.body, el)}`.replace(/^\//, "//"));   // no anchor at all: from the body
        return out;
    }
    function html1(el) {
        // the element and its children, grandchildren folded to "...": enough to see what it is
        const c = el.cloneNode(true);                // data-oe-* is in the data-oe: line already
        for (const k of Array.from(c.children)) if (k.children.length) k.innerHTML = "...";
        for (const n of [c, ...c.querySelectorAll("*")]) for (const a of Array.from(n.attributes)) if (a.name.startsWith("data-oe-")) n.removeAttribute(a.name);
        return short(c.outerHTML.replace(/\s+/g, " "), 160);
    }
    function pack(el) {
        const r = el.getBoundingClientRect();
        const html = el.outerHTML.replace(/\s+/g, " ");
        const P = page(), notes = [];
        const V = P.kind === "backend" ? viewOf(el) : null;
        if (V) { P.view_id = V.id; P.view_xmlid = V.xmlid; }
        const root = window.odoo && odoo.__WOWL_DEBUG__ && odoo.__WOWL_DEBUG__.root;
        if (!root) notes.push("no OWL root on this page (odoo.__WOWL_DEBUG__ is not set: page still loading, or not an Odoo 17+ page)");
        const css = cssRules(el);
        if (css.unreadable.length) notes.push(`${css.unreadable.length} cross-origin stylesheet(s) not readable: ${short(css.unreadable.join(" "), 200)}`);
        const anchor = anchorOf(el);
        return {
            kind: "odoo-agent context pack v2",
            page: P,
            components: components(el),
            element: { tag: el.tagName.toLowerCase(), classes: Array.from(el.classList), id: el.id || "",
                       name: el.getAttribute("name") || el.dataset.name || "", text: short((el.innerText || "").replace(/\s+/g, " ").trim(), 200),
                       rect: [Math.round(r.x), Math.round(r.y), Math.round(r.width), Math.round(r.height)],
                       style: el.getAttribute("style") || "", html: short(html, 1500), html1: html1(el) },
            field: fieldOf(el),
            path: pathOf(el),
            anchor: anchor ? step(anchor) : "",
            data_oe: dataOe(el),
            record: recordOf(el),
            ids: idLines(el, P),
            xpaths: xpaths(el, P),
            css,
            computed: computed(el),
            notes,
        };
    }
    function where(p) {
        const P = p.page;
        if (P.kind === "backend") {
            return `backend ${P.view || ""} of ${P.model || "?"}${P.record ? " #" + P.record : ""}` + (P.action ? `, action ${P.action}` : "");
        }
        // main object only for a real record (website.page(3,), product.template(5,)); ir.ui.view(N) is the page's own
        // view: the `template:` line says which one
        return `${P.kind} page${realObj(P) ? " " + P.main_object : ""}`;
    }
    const realObj = (P) => P.main_object && !/^ir\.ui\.view\(/.test(P.main_object);
    function oneComp(p) {
        // the one component worth naming: the field widget (the one inside Field), else the innermost
        const k = p.components.findIndex((x) => x.name === "Field");
        const c = p.components[k > 0 ? k - 1 : 0];
        return c ? c.name + (c.template ? ` (${c.template})` : "") : "";
    }
    const viewLine = (P) => (P.view_id ? `${P.view || ""} ${P.view_xmlid || ""} (id ${P.view_id})`.replace(/\s+/g, " ").trim() : "");
    function toShort(p) {
        // about 6 to 10 lines: what `odoo-agent pick` needs to find the source; Shift+click gives the full pack
        const P = p.page, E = p.element, back = P.kind === "backend";
        const lines = [P.kind === "static" ? "[odoo-agent pick] not an Odoo page (no Odoo web client or website here): a plain HTML page"
            : `[odoo-agent pick] Odoo${P.odoo ? " " + P.odoo : ""}${P.owl ? ", OWL " + P.owl : ""}: ${where(p)}`];
        const kv = (k, v) => { if (v) lines.push(`${k}: ${v}`); };
        kv("url", P.url + (back ? "" : `  (route ${location.pathname})`));
        if (!back) kv("template", P.view_xmlid || P.template);
        if (!back) kv("record", p.record);
        const cls = E.classes.filter((c) => STABLE.test(c));
        kv("element", `<${E.tag}>${cls.length ? " ." + cls.join(".") : ""}` + (E.id && goodId(E.id) ? ` #${E.id}` : "") +
            (E.name && !p.field ? ` name=${E.name}` : ""));
        kv("field", p.field);
        if (back) kv("view", viewLine(P));
        for (const [k, v] of p.ids) kv(k, v);
        if (back) kv("arch node", P.arch_node);
        const named = /^\/\/(button|page|setting|group|filter)\[@(?:name|id)='([^']+)'\]$/.exec(p.xpaths[0] || "");
        if (named && !p.ids.some(([k]) => k === named[1])) kv(named[1], named[2]);
        kv("xpath", p.xpaths[0]);
        if (back) kv("component", oneComp(p));
        lines.push("lens build: __PICKER_BUILD__");
        lines.push(P.kind === "static" ? "edit the page's own HTML / CSS file: odoo_pick has no Odoo source for it"
            : "run odoo_pick on this for sources, a tested xpath and the inherit snippet");
        return lines.join("\n") + "\n";
    }
    function toText(p, mode) {
        // Alt+click: the xpath line, then the page's identifiers when it has some (`odoo-agent pick` reads line 1)
        if (mode === "xpath") {
            return (p.xpaths[0] || "") + "\n";             // Alt+click: the xpath only
        }
        if (mode !== "full") return toShort(p);
        const P = p.page, E = p.element, back = P.kind === "backend";
        const comps = p.components.slice(0, 6).map((x) => x.name + (x.template ? ` (${x.template})` : "")).join(" < ");
        const props = p.components[0] && Object.keys(p.components[0].props).length
            ? short(JSON.stringify(p.components[0].props), 300) : "";
        const lines = [`[odoo-agent pick] Odoo${P.odoo ? " " + P.odoo : ""}${P.owl ? ", OWL " + P.owl : ""}: ${where(p)}`];
        const kv = (k, v) => { if (v !== undefined && v !== null && v !== "") lines.push(`${k}: ${v}`); };
        kv("url", P.url + (back ? "" : `  (route ${location.pathname})`));
        kv("kind", P.kind);
        if (back) {
            kv("model", P.model);
            kv("view", `${P.view || ""}${P.view_xmlid ? " " + P.view_xmlid : ""}${P.view_id ? ` (id ${P.view_id})` : ""}`.trim());
            kv("arch node", P.arch_node);
        } else {
            kv("template", P.view_xmlid || P.template ||
                "not exposed (Odoo sets data-view-xmlid on <html> only for website editors; 20 tags the body class)");
            if (realObj(P)) kv("main object", P.main_object);
            kv("body class", P.body_class);
        }
        if (!p.ids.some(([k]) => k === "record")) kv("record", p.record);
        for (const [k, v] of p.ids) kv(k, v);
        kv("element", `<${E.tag}>${E.classes.length ? " ." + E.classes.join(".") : ""}${E.text ? ` "${short(E.text, 60)}"` : ""}` +
            (p.field && !p.field.startsWith("block ") ? `, field ${p.field}` : ""));
        kv("field", p.field);
        if (comps) kv("components (inner < outer)", comps);
        else kv("components", `none (${back ? "no OWL component holds this element" : "server-rendered QWeb page: OWL only mounts MainComponentsContainer here"})`);
        if (props) kv(`props of ${p.components[0].name}`, props);
        kv("path", p.path);
        kv("anchor", p.anchor);
        kv("data-oe", p.data_oe);
        kv("xpath", p.xpaths[0]);
        for (const x of p.xpaths.slice(1, 5)) kv("xpath alt", x);
        if (p.css.lines.length) {
            kv("css rules", `${p.css.lines.length} of ${p.css.matched} matched rules shown, ${p.css.cut} cut` +
                (p.css.wide ? `, ${p.css.wide} page-wide (*, bare tags) left out` : "") + (p.css.nutil ? `, ${p.css.nutil} utilities below` : ""));
            lines.push(...p.css.lines.map((r) => "  " + r));
        }
        kv("utilities", p.css.utilities);
        kv("inline style", short(E.style, 300));
        kv("style", Object.entries(p.computed).map(([k, v]) => k + " " + v).join(", ") + `, size ${E.rect[2]}x${E.rect[3]}`);
        kv("note", P.arch_note);
        for (const n of p.notes) kv("note", n);
        kv("lens build", "__PICKER_BUILD__");
        kv("html", E.html1);
        return lines.join("\n") + "\n";
    }
    function copy(text) {
        if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text);
        const t = document.createElement("textarea");           // http on a LAN address: no clipboard API
        t.value = text; document.body.append(t); t.select(); document.execCommand("copy"); t.remove();
        return Promise.resolve();
    }
    function toast(title, detail, ok) {
        const d = card(head(`${ok ? `<span style="color:${C.accent}">&#10003;</span> ` : ""}${esc(title)}`) +
            `<div>${detail}</div>` + hint(ok ? "paste it into your agent's chat" : "nothing was copied"), 4200);
        if (!ok) d.style.borderLeftColor = "#F59E0B";
    }
    // ── the named Odoo things under the pointer: Ctrl+click copies the deepest one's bare name, every pick lists them ──
    // every named thing on the way up from el (a field, statusbar value, button, tab, group, separator, menu, search
    // facet / filter / panel section, website field / block, record, view, template), the deepest first. The DOM names
    // come from the 17 to 20 web client: ViewButton name / type, StatusBarField data-value, Notebook nav-link name,
    // NavBar data-menu-xmlid / data-section; groups, filters and panel sections carry no name in the page: the view
    // arch / search model gives it. A type="action" button holds the action's database id (%(xml_id)d is resolved
    // when the view is saved): xmlidOf turns it back into the xml id
    const env0 = () => { try { return odoo.__WOWL_DEBUG__.root.env; } catch (e) { return null; } };
    const depth = (n) => { let k = 0; for (; n; n = n.parentElement) k++; return k; };
    function propsIn(el, pick) {
        // the first value pick(props, node) gives on the component chain, deepest first
        for (const n of chainFor(el)) {
            try { const v = pick(n.props || (n.component && n.component.props) || {}, n); if (v) return v; } catch (e) { /* signal props */ }
        }
        return null;
    }
    const modelAt = (el) => propsIn(el, (p) => (p.record && p.record.resModel) || (p.list && p.list.resModel) || p.resModel) || page().model || "";
    function recUrl(href) {
        // the record in the URL: #id=5&model=sale.order (17), /odoo/sale.order/5 or /odoo/<action path>/5 (18+, the
        // model only when the path is one)
        const u = new URL(href), h = new URLSearchParams(u.hash.slice(1));
        if (/^\d+$/.test(h.get("id") || "")) return { model: h.get("model") || "", id: h.get("id") };
        const m = /^\/odoo\/(?:.*\/)?([^/]+)\/(\d+)\/?$/.exec(u.pathname);
        return m ? { model: m[1].includes(".") ? m[1] : "", id: m[2] } : null;
    }
    function actUrl(href) {
        // the window action in the URL: #action=123 or #action=sale.action_x (17), /odoo/action-123 or /odoo/<path>
        // (18+; /odoo/<model>/5 names no action)
        const u = new URL(href), h = new URLSearchParams(u.hash.slice(1)).get("action");
        const m = /^\/odoo\/([^/.]+)(?:\/|$)/.exec(u.pathname);
        return h || (m ? m[1].replace(/^action-/, "") : "");
    }
    function actionOf() {
        // the page's window action: the web client's current controller (xml_id, id, path, res_model), else the URL
        let a = {};
        try { a = odoo.__WOWL_DEBUG__.root.env.services.action.currentController.action || {}; } catch (e) { /* no web client */ }
        const u = actUrl(location.href), id = a.id || (/^\d+$/.test(u) ? u : ""), path = a.path || (/^[\w-]+$/.test(u) && !id ? u : "");
        const xmlid = a.xml_id || (/\./.test(u) ? u : "") || (id ? xmlidOf("ir.actions.%", id) : "");
        if (!xmlid && !id && !path) return "";
        return (xmlid || path || id) + ` (${[id && xmlid ? "id " + id : "", path && xmlid ? "path " + path : "", a.res_model || ""].filter(Boolean).join(", ")})`.replace(" ()", "");
    }
    function menuPath(actionId) {
        // the menu that opens this action, from the current app down (menu service: getCurrentApp, getMenuAsTree)
        try {
            const ms = env0().services.menu, app = ms.getCurrentApp();
            const walk = (m, trail) => {
                // the deepest menu opening it: an app's root often opens the same action (Purchase: the RFQs)
                const t = [...trail, m];
                for (const c of m.childrenTree || []) { const r = walk(c, t); if (r) return r; }
                return actionId && m.actionID === actionId ? t : null;
            };
            const p = walk(ms.getMenuAsTree(app.id), []);         // an action no menu of this app opens: no line
            if (!p) return "";
            return p.map((m) => m.name).join(" / ") + ` (${p[p.length - 1].xmlid})`;
        } catch (e) { return ""; }
    }
    const SKIND = { filter: "filter", dateFilter: "filter", groupBy: "group by", dateGroupBy: "group by", field: "search field", favorite: "favorite" };
    // the bare name: a group-by's field, a filter's name, a search field's field, a favorite's title
    const sName = (i) => (i.type === "favorite" ? i.description : /roupBy$/.test(i.type) ? i.fieldName || i.name : i.name || i.fieldName);
    const sItem = (i) => (SKIND[i.type] || i.type) + " " + (i.type === "favorite" ? `"${i.description}"` :
        (i.name || i.fieldName) + (i.name && i.fieldName && i.name !== i.fieldName ? ` (${i.fieldName})` : ""));
    const searchOf = (el) => propsIn(el, (p, n) => n.component && n.component.env && n.component.env.searchModel);
    function searchLine(sm) {
        // the active facets: filters, group-bys, search fields, favorites ("; " between facets)
        try {
            return sm.facets.map((F) => sm.getSearchItems((i) => i.groupId === F.groupId && i.isActive).map(sItem).join(", "))
                .filter(Boolean).join("; ");
        } catch (e) { return ""; }
    }
    const KIND = { field: "Field name", statusbar: "Statusbar value", button: "Button name", page: "Page name", group: "Group name",
        separator: "Separator", label: "Label", menu: "Menu xml id", facet: "Search facet", filter: "Filter name",
        panel: "Search panel field", searchview: "Search view xml id", column: "Column name", widget: "Widget name",
        chatter: "Mail part", block: "Block name", template: "Template", record: "Record", view: "View xml id" };
    function menuNode(el) {
        // a menu entry with no data-menu-xmlid: the app's name in the navbar (Enterprise: the home menu toggle shows
        // it), a group header of a section's dropdown (its sub-menus listed under it), a link with menu_id= (17)
        // -> a stand-in {dataset: {menuXmlid, section}} from the menu service, else from the menu_id lookup
        let ms = null, app = null;
        try { ms = env0().services.menu; app = ms.getCurrentApp(); } catch (e) { /* no menu service */ }
        const as = (m) => (m && m.xmlid ? { dataset: { menuXmlid: m.xmlid, section: String(m.id) }, getAttribute: () => "", querySelector: () => null } : null);
        if (el.closest(".o_menu_brand, .o_menu_toggle .o_menu_brand_icon") || (el.closest(".o_menu_toggle") && el.closest(".o_menu_toggle").querySelector(".o_menu_brand"))) return as(app);
        const gh = el.closest(".dropdown-menu_group, .o-dropdown--menu .dropdown-header");
        if (gh && app) {
            const name = (gh.textContent || "").trim(), find = (m) => (m.name === name && (m.children || []).length ? m : (m.childrenTree || []).map(find).find(Boolean));
            try { return as(find(ms.getMenuAsTree(app.id))); } catch (e) { return null; }
        }
        const a = el.closest("a[href*='menu_id=']"), id = a && /[#&?]menu_id=(\d+)/.exec(a.getAttribute("href"));
        if (id) {
            let m = null;
            try { m = ms.getMenu(+id[1]); } catch (e) { /* no menu service */ }
            return as(m) || (xmlidOf("ir.ui.menu", id[1]) ? as({ xmlid: XMLID["ir.ui.menu," + id[1]], id: id[1] }) : null);
        }
        return null;
    }
    function things(el) {
        // [{kind, name: the bare technical name, text: with its kind, as: how it reads as context, key + v: its line in
        // a pick, d: depth}], deepest first
        const P = page(), back = P.kind === "backend", found = [];
        // as (the context form) defaults to the text, v (the pick line) to the name, d to the node's depth
        const add = (node, t) => { if (t.name) found.push(Object.assign({ as: t.text, v: t.name, d: node ? depth(node) : 0 }, t)); };
        const txt = (n) => (n.textContent || "").replace(/\s+/g, " ").trim();
        const f = fieldAt(el);
        if (f) {
            const own = f.node.contains(el) ? f.node : el, full = (n, name) => { const m = modelAt(n); return (m ? m + "." : "") + name; };
            const sb = el.closest(".o_statusbar_status [data-value]");
            if (sb && f.node.contains(sb)) {
                add(sb, { kind: "statusbar", name: sb.dataset.value, text: `${full(f.node, f.name)} = ${lit(sb.dataset.value)} (statusbar value)`,
                    key: "statusbar", v: `${f.name} = ${sb.dataset.value}` });
            }
            add(own, { kind: "field", name: f.name, text: full(f.node, f.name) });
            const up = own.parentElement && own.parentElement.closest(".o_field_widget[name]");     // the x2many around it
            if (up) add(up, { kind: "field", name: up.getAttribute("name"), text: full(up, up.getAttribute("name")) });
        } else {
            // a list column that is not one field: a <column name="..."> group (its header, its cell's padding) or a
            // <widget name="..."> column
            const tg = target(el);
            if (tg && tg.name && (tg.tag === "column" || tg.tag === "widget")) {
                add(tg.node, { kind: tg.tag, name: tg.name, text: `${tg.tag} ${tg.name}`, key: tg.tag });
            }
        }
        const b = el.closest("button[name][type=object], button[name][type=action], a[name][type=object], a[name][type=action], button[special], a[special]");
        if (b) {
            const nm = b.getAttribute("name") || "", type = b.getAttribute("type") || "", sp = b.getAttribute("special") || "";
            const x = type === "action" && /^\d+$/.test(nm) ? xmlidOf("ir.actions.%", nm) : "";
            const v = nm ? (x ? `${x} (action ${nm})` : `${nm} (${type})`) : `special=${sp}`;
            const stat = b.querySelector(".o_field_widget[name]");
            add(b, { kind: "button", name: x || nm || sp, text: `button ${v}` + (stat ? ` with field ${stat.getAttribute("name")}` : ""),
                as: `button ${v}`, key: "button", v });
        }
        // the chatter and the other mail pieces (17 to 20): each part carries its component's class,
        // o-mail-<Component>[-<part>] (o-mail-Chatter-sendMessage, o-mail-Followers-button); a message, activity,
        // attachment or follower shown is a record of the mail store (props.message / activity / attachment / follower);
        // a message's action buttons have the action's id in name=. Most specific first: the action, the record, the part
        if (el.closest("[class*='o-mail-']")) {
            const MR = { message: "mail.message", activity: "mail.activity", attachment: "ir.attachment", follower: "mail.followers" };
            const hit = propsIn(el, (p, n) => {
                for (const k in MR) if (p[k] && /^\d+$/.test(String(p[k].id))) return { k, id: p[k].id, node: topEls(n, 0).find((t) => t.contains(el)) };
                return null;
            });
            // a button of a message / activity (Expand, Mark as done) is named by its part, not by the record around it
            const btn = el.closest("button, a, [role=button]"), own = btn && hit && hit.node && hit.node.contains(btn);
            const rd = hit && hit.node ? depth(hit.node) : 0;
            for (let n = el; n && n !== document.body; n = n.parentElement) {
                // the last such class: t-att-class adds the specific one after the shared one (ActionList-button Message-moreAction)
                const c = [...n.classList].map((x) => /^o-mail-([A-Z]\w*)(?:-(\w+))?$/.exec(x)).filter(Boolean).pop();
                if (!c) continue;
                const nm = c[1] + (c[2] ? "." + c[2] : "");
                add(n, { kind: "chatter", name: nm, text: `mail ${nm}`, key: "chatter", d: rd && !own ? Math.min(depth(n), rd - 0.5) : depth(n) });
                break;
            }
            if (hit) {
                const rn = `${MR[hit.k]},${hit.id}`;
                add(el, { kind: "record", name: rn, text: rn, key: "mail record", d: rd || depth(el) - 0.4 });
            }
            const ma = el.closest(".o-mail-ActionList [name], .o-mail-Message-actions [name]"), an = ma && ma.getAttribute("name");
            if (an && !/undefined/.test(an)) add(ma, { kind: "chatter", name: an, text: `message action ${an}`, key: "message action", d: depth(ma) + 0.1 });
        }
        const tab = el.closest(".o_notebook_headers .nav-link"), pane = !tab && el.closest(".o_notebook .tab-pane");
        const head = tab || (pane && pane.closest(".o_notebook").querySelector(".o_notebook_headers .nav-link.active"));
        const pn = head && head.getAttribute("name");
        if (pn) add(tab || pane, { kind: "page", name: pn, text: `page ${pn} ("${txt(head)}")`, key: "page", v: `${pn} ("${txt(head)}")` });
        const doc = back ? archOf(el) : null;
        // the nearest named group; none named (purchase's header groups): the innermost one's best xpath (by a field
        // of its own: //field[@name='partner_id']/..)
        let g0 = null, gd = null, gn = "";
        for (let d = el.closest(".o_inner_group, .o_group"); doc && d; d = d.parentElement && d.parentElement.closest(".o_inner_group, .o_group")) {
            const g = boxNode(d, (n) => n.tagName === "group", doc) || emptyGroup(d, doc);
            if (g && !g0) { g0 = g; gd = d; }
            if ((gn = g && g.getAttribute("name"))) { add(d, { kind: "group", name: gn, text: `group ${gn}`, key: "group" }); g0 = g; break; }
        }
        if (g0 && !gn) {
            const x = byField(doc, g0) || archXpaths(doc, g0)[0];
            add(gd, { kind: "groupx", name: x, text: `group with no name: ${x}`, key: "group" });
        }
        const sep = el.closest(".o_horizontal_separator");
        // a group's title (<group string="purchase">) is drawn as a separator: the group answers for it
        const title = sep && g0 && !all(doc, `separator[string="${q(txt(sep))}"]`).length && (g0.getAttribute("string") || "").toLowerCase() === txt(sep).toLowerCase();
        if (sep && !title) {
            // its name in the arch, else its text (a separator has no other handle)
            const s = doc ? all(doc, `separator[string="${q(txt(sep))}"]`) : [], sn = s.length === 1 && s[0].getAttribute("name");
            add(sep, { kind: "separator", name: sn || txt(sep), text: `separator ${sn ? sn + " " : ""}("${txt(sep)}")`, key: "separator", v: sn || `"${txt(sep)}"` });
        }
        const lab = !f && el.closest(".o_form_label");
        if (lab && txt(lab)) add(lab, { kind: "label", name: txt(lab), text: `label "${txt(lab)}"`, key: "label", v: `"${txt(lab)}"` });
        const mi = el.closest("[data-menu-xmlid]") || menuNode(el);
        if (mi) {
            const sec = mi.dataset.section || ((mi.querySelector("[data-section]") || {}).dataset || {}).section;
            let act = "";
            try {
                const m = env0().services.menu.getMenu(+sec);
                if (m && m.actionID) act = xmlidOf("ir.actions.%", m.actionID) || m.actionID;
            } catch (e) { /* no menu service */ }
            const h = !act && /[?&#]action=(\d+)|\/odoo\/(?:action-)?([\w.-]+)/.exec(mi.getAttribute("href") || "");
            if (h) act = h[1] || h[2];
            const v = mi.dataset.menuXmlid + (act ? ` (action ${act})` : "");
            add(mi.nodeType ? mi : el, { kind: "menu", name: mi.dataset.menuXmlid, text: `menu ${v}`, key: "menu item", v });
        }
        const sm = searchOf(el);
        if (sm) {
            const of = sm.resModel ? ` in ${sm.resModel} search view` : "";
            try {
                const facet = el.closest(".o_searchview_facet");
                if (facet) {
                    const F = sm.facets[[...(facet.closest(".o_searchview") || document).querySelectorAll(".o_searchview_facet")].indexOf(facet)];
                    const its = F ? sm.getSearchItems((i) => i.groupId === F.groupId && i.isActive) : [];
                    if (its.length) add(facet, { kind: "facet", name: its.map(sName).join(", "), text: "facet " + its.map(sItem).join(", ") + of,
                        key: "facet", v: its.map(sItem).join(", ") });
                }
                const item = el.closest(".o_menu_item"), col = item && item.closest(".o_filter_menu, .o_group_by_menu, .o_favorite_menu");
                if (col) {
                    // the menu lists the search items by their label: the one item of that menu with that label
                    const types = col.matches(".o_filter_menu") ? ["filter", "dateFilter"] : col.matches(".o_group_by_menu") ? ["groupBy", "dateGroupBy"] : ["favorite"];
                    const its = sm.getSearchItems((i) => types.includes(i.type) && i.description === txt(item));
                    if (its.length === 1) add(item, { kind: "filter", name: sName(its[0]), text: sItem(its[0]) + of, key: "search item", v: sItem(its[0]) });
                }
                const ps = el.closest(".o_search_panel_section");
                if (ps) {
                    const secs = sm.getSections(), h = txt(ps.querySelector(".o_search_panel_section_header") || ps);
                    const all1 = [...(ps.closest(".o_search_panel") || document).querySelectorAll(".o_search_panel_section")];
                    const s = secs.find((x) => x.description === h) || secs[all1.indexOf(ps)];
                    if (s) add(ps, { kind: "panel", name: s.fieldName, text: `search panel ${s.fieldName} (${s.type})` + of, key: "search panel", v: `${s.fieldName} (${s.type})` });
                }
            } catch (e) { /* another search model shape */ }
        }
        if (!back) {
            // website / portal: a record's field, a view's arch (editors), a building block, the page's template
            const oe = el.closest("[data-oe-model][data-oe-id]");
            if (oe && oe.dataset.oeModel === "ir.ui.view") {
                const x = xmlidOf("ir.ui.view", oe.dataset.oeId) || `ir.ui.view,${oe.dataset.oeId}`;
                add(oe, { kind: "template", name: x, text: `template ${x}` + (oe.dataset.oeXpath ? ` at ${oe.dataset.oeXpath}` : "") });
            } else if (oe && oe.dataset.oeField) {
                add(oe, { kind: "field", name: oe.dataset.oeField, text: `${oe.dataset.oeModel}.${oe.dataset.oeField} (record ${oe.dataset.oeId})` });
            } else if (oe) {
                add(oe, { kind: "record", name: `${oe.dataset.oeModel},${oe.dataset.oeId}`, text: `${oe.dataset.oeModel},${oe.dataset.oeId}` });
            }
            const blk = el.closest("[data-snippet]");
            if (blk) add(blk, { kind: "block", name: blk.dataset.snippet, text: `block ${blk.dataset.snippet}` + (blk.dataset.name ? ` ("${blk.dataset.name}")` : "") });
            const mo = realObj(P) && /^([\w.]+)\((\d+),?\)$/.exec(P.main_object);
            if (mo) add(document.body, { kind: "record", name: `${mo[1]},${mo[2]}`, text: `${mo[1]},${mo[2]}` });
            const tp = P.view_xmlid || P.template, guess = / \(guess from body class .*\)$/.test(tp);
            if (tp) add(null, { kind: "template", name: tp.split(" ")[0], text: `template ${tp.split(" ")[0]}${guess ? " (guess)" : ""}` });
        } else {
            // the record: the nearest component that shows one (a form, a kanban card), else the page's (URL / action)
            // a field widget has props.record too (the line it shows): only a view's own record counts (a form, a
            // kanban card: props.record and no props.name), a new one by its model
            const rec = propsIn(el, (p, n) => p.record && p.record.resModel && !p.name &&
                { r: p.record, node: topEls(n, 0).find((t) => t.contains(el)) });
            const u = recUrl(location.href) || {}, rm = rec ? rec.r.resModel : P.model || u.model, ri = rec ? rec.r.resId : P.record || u.id;
            const V = viewOf(el) || {}, type = V.type || P.view || "", m = modelAt(el);
            const inForm = type === "form" || (rec && el.closest(".o_form_view"));
            if (rm && (ri || inForm)) {
                const rn = ri ? `${rm},${ri}` : rm;
                // a form's own record ranks under the form view: Ctrl+click on a bare spot of a form gives the view's
                // xml id (the record stays a pick line); a card or a line inside the form keeps its own record
                const card = rec && rec.node && rec.node.closest(".o_kanban_record, .o_data_row");
                add(rec && rec.node ? rec.node : document.body, { kind: "record", name: rn, text: ri ? rn : `${rm} (a new record)`, key: "record", v: ri ? rn : `${rm} (new)`, ...(inForm && !card ? { d: -1 } : {}) });
            }
            const sv = el.closest(".o_searchview, .o_cp_searchview, .o_control_panel_navigation .o_searchview_input_container") && searchOf(el);
            if (sv && sv.searchViewId && !el.closest(".o_searchview_facet")) {
                const x = xmlidOf("ir.ui.view", sv.searchViewId) || `ir.ui.view,${sv.searchViewId}`;
                add(el.closest(".o_searchview") || el, { kind: "searchview", name: x, text: `search view ${x} of ${sv.resModel || "?"}` });
            }
            if (V.id) {
                add(null, { kind: "view", name: V.xmlid || `ir.ui.view,${V.id}`, text: `${type} view ${V.xmlid ? V.xmlid + " " : ""}of ${m || "?"}` +
                    (V.xmlid ? "" : ` (view id ${V.id})`), as: `${type} view` + (V.xmlid ? " " + V.xmlid : "") });
            } else if (type) {
                found.push({ kind: "view", name: "", text: "", as: `${type} view` + (V.xmlid ? " " + V.xmlid : ""), d: 0 });   // context only
            }
        }
        return found.sort((a, b) => b.d - a.d);          // stable: same depth keeps the order above
    }
    function named(el) {
        // Ctrl+click: the bare technical name of the deepest named thing; the toast shows it with its context ("in" the
        // field or button around it, else the view or template)
        // a group with no name has only an xpath: never a Ctrl+click answer (the view's xml id is, under it)
        const found = things(el).filter((t) => (t.name && t.kind !== "groupx") || t.kind === "view"), it = found.find((t) => t.name);
        if (!it) return null;
        const CTX = ["field", "button", "view", "template"];
        const ctx = !["menu", "facet", "filter", "panel", "view", "template"].includes(it.kind) &&
            found.slice(found.indexOf(it) + 1).find((c) => CTX.includes(c.kind) && !it.text.includes(c.as));
        return { kind: it.kind, name: it.name, text: it.text + (ctx ? " in " + ctx.as : "") };
    }
    function dropdownOf(el) {
        // which dropdown an element is in or opens: its toggle's label (title, data-tooltip, aria-label, text) and the
        // Odoo class of the place it sits in (o_cp_action_menus: the gear Actions menu of the control panel,
        // o_dropdown_kanban: a kanban card's menu...). An open menu is a popover: its toggle is the one aria-expanded
        let tg = el.closest(".dropdown-toggle, .o-dropdown");
        if (!tg && el.closest(".o-dropdown--menu, .o_popover .dropdown-menu")) tg = document.querySelector(".o-dropdown[aria-expanded='true'], .dropdown-toggle[aria-expanded='true']");
        if (!tg) return "";
        // 17 puts the label on the icon inside (<i class="fa fa-cog" data-tooltip="Actions">)
        const said = (n) => n && (n.getAttribute("title") || n.dataset.tooltip || n.getAttribute("aria-label"));
        const lab = (said(tg) || said(tg.querySelector("[title], [data-tooltip], [aria-label]")) || (tg.textContent || "").replace(/\s+/g, " ").trim()).slice(0, 60);
        let where = "";
        for (let n = tg; n && n !== document.body && !where; n = n.parentElement) {
            where = [...n.classList].find((c) => /^(o_|o-)/.test(c) && !/^(o-dropdown|o_btn|o-navigable|o_popover)/.test(c) && c !== "o-dropdown--menu") || "";
        }
        return `${lab ? `"${lab}"` : "(no label)"}` + (where ? ` in ${where}` : "") + (el.closest(".o-dropdown--menu, .dropdown-menu") ? " (an item of its menu)" : "");
    }
    function idLines(el, P) {
        // the identifiers a pick carries (only those that exist): the named things under the pointer, the record, the
        // window action, the active search, the menu path
        const out = [], keys = new Set(), back = P.kind === "backend";
        for (const t of things(el)) if (t.key && !keys.has(t.key)) { keys.add(t.key); out.push([t.key, t.v]); }
        const dd = dropdownOf(el);
        if (dd) out.push(["dropdown", dd]);
        if (!back) return out;
        const A = actionOf();
        if (A) out.push(["action", A]);
        const sm = searchOf(el) || {}, sl = searchLine(sm);
        if (sl) out.push(["search", sl]);
        if (sm.searchViewId) out.push(["search view", `${xmlidOf("ir.ui.view", sm.searchViewId) || "?"} (id ${sm.searchViewId})`]);
        let aid = 0;
        try { aid = odoo.__WOWL_DEBUG__.root.env.services.action.currentController.action.id; } catch (e) { /* no web client */ }
        const mp = menuPath(aid);
        if (mp) out.push(["menu", mp]);
        return out;
    }
    function onMove(e) {
        const el = e.target; if (!(el instanceof Element) || box.contains(el) || el === tip || intro.contains(el)) return;
        const r = el.getBoundingClientRect();
        Object.assign(box.style, { left: r.x + "px", top: r.y + "px", width: r.width + "px", height: r.height + "px" });
        const comp = (components(el)[0] || {}).name || "";
        if (document.querySelector(".o_web_client")) viewOf(el);       // reads the view's xml id once, before the click
        const cls = el.classList.length ? "." + Array.from(el.classList).slice(0, 3).join(".") : "";
        tip.innerHTML = `<span style="color:${C.accent}">${esc(el.tagName.toLowerCase())}</span>` +
            `<span style="color:${C.mute}">${esc(cls)}</span>` +
            (comp ? `<span style="color:${C.mute}"> &nbsp;in&nbsp; </span><span style="font-family:${SERIF};font-style:italic">${esc(comp)}</span>` : "") +
            (() => {
                // Ctrl (Cmd) held: what a Ctrl+click copies (and an action's xml id read before the click)
                const ctl = e.ctrlKey || e.metaKey, t = ctl ? named(el) : fieldAt(el);
                return t ? `<span style="color:${C.mute}"> &nbsp;${ctl ? "copies" : "field"}&nbsp; </span><span style="color:${C.accent}">${esc(t.name)}</span>` : "";
            })();
        const ab = el.closest("[type=action][name]");
        if (ab && /^\d+$/.test(ab.getAttribute("name"))) xmlidOf("ir.actions.%", ab.getAttribute("name"));
        const above = r.y > 34;
        Object.assign(tip.style, { left: Math.max(6, Math.min(r.x, innerWidth - 320)) + "px",
                                   top: (above ? r.y - 30 : Math.min(r.bottom + 8, innerHeight - 30)) + "px" });
    }
    function onClick(e) {
        e.preventDefault(); e.stopPropagation(); e.stopImmediatePropagation();
        unhide();
        const el = e.target, fail = () => toast("Could not copy", "The browser blocked the clipboard: see the console.", false);
        // Ctrl+click (Cmd+click on a Mac): only the bare technical name of what was clicked (partner_id, action_confirm,
        // sale.action_view_invoice, sale.order,5), for a quick ask; the toast says what it is. A click, like every other
        // pick, so the picker closes once it is copied (a key left the box running); off anything named it says so and
        // keeps running. The default (a new tab on a link) is prevented above. xml ids still in flight: waited for
        if (e.ctrlKey || e.metaKey) {
            if (!named(el)) return say("Nothing named here: Ctrl+click a field, button, tab, menu, filter or the record itself.");
            stop();
            return settle(() => {
                const t = named(el);
                return copy(t.name).then(() => toast(`${KIND[t.kind]} copied`, `<span style="color:${C.accent};word-break:break-all">${esc(t.name)}</span>` +
                    (t.text !== t.name ? `<div style="color:${C.mute}">${esc(t.text)}</div>` : ""), true), fail);
            });
        }
        const mode = e.altKey ? "xpath" : e.shiftKey ? "full" : "short", first = pack(el);
        stop();
        const go = (p) => {
            const where = (p.components[0] || {}).name || "this page", text = toText(p, mode);
            const what = mode === "xpath" ? (p.xpaths[0] ? `xpath <span style="color:${C.accent};word-break:break-all">${esc(p.xpaths[0])}</span>` : "no xpath for this element")
                : `<span style="color:${C.accent}">&lt;${esc(p.element.tag)}&gt;</span> in <span style="font-family:${SERIF};font-style:italic">${esc(where)}</span>`;
            const title = { xpath: "Xpath copied", full: "Full pick copied", short: "Copied for agent" }[mode];
            console.log("[odoo-agent] context pack", p);
            return copy(text).then(() => toast(title, what + `<div style="color:${C.mute}">${text.split("\n").length - 1} lines, ${text.length} chars</div>`, true), fail);
        };
        return PEND.size ? settle(() => go(pack(el))) : go(first);
    }
    function onKey(e) {
        if (e.key === "Escape") return stop();
    }
    function stop() {
        document.removeEventListener("mousemove", onMove, true);
        window.removeEventListener("click", onClick, true);
        for (const t of GUARD) window.removeEventListener(t, guard, true);
        unhide();
        document.removeEventListener("keydown", onKey, true);
        box.remove(); tip.remove(); intro.remove(); delete window.__oaPicker;
    }
    // a pick is not a click on the page: the press before it is swallowed too, on the window in the capture phase (the
    // first listener there is). Odoo acts on pointerdown / mousedown (an editable list row opens, a dropdown toggles) and
    // on auxclick (t-custom-click: Ctrl+click = open in a new tab, web/static/src/env.js), and the browser opens a
    // Ctrl+clicked link in a new tab: none of it happens while the lens runs
    const GUARD = ["pointerdown", "mousedown", "pointerup", "mouseup", "auxclick", "dblclick"];
    // Odoo's WebClient.onGlobalClick (window, capture, registered long before the lens: 17 to 20) stops every other
    // listener of a Ctrl+click inside an <a href> so the browser opens it in a new tab: the lens never saw the click.
    // On the Ctrl press the link's href is put aside (data-oa-href), so that check lets the click through to the lens;
    // the click puts it back first thing (a second at most if no click comes)
    function guard(e) {
        if (!(e.target instanceof Element) || intro.contains(e.target)) return;
        e.preventDefault(); e.stopPropagation(); e.stopImmediatePropagation();
        const a = (e.ctrlKey || e.metaKey) && /down$/.test(e.type) && e.target.closest("a[href]");
        if (a) { a.dataset.oaHref = a.getAttribute("href"); a.removeAttribute("href"); setTimeout(unhide, 1000); }
    }
    function unhide() {
        for (const a of document.querySelectorAll("a[data-oa-href]")) { a.setAttribute("href", a.dataset.oaHref); delete a.dataset.oaHref; }
    }
    for (const t of GUARD) window.addEventListener(t, guard, true);
    document.addEventListener("mousemove", onMove, true);
    window.addEventListener("click", onClick, true);
    document.addEventListener("keydown", onKey, true);
    window.__oaPicker = { stop, pack, text: (el, mode) => toText(pack(el), mode || "full"), archOf, archNode, target, columnOf, named, recUrl, actUrl };   // the last seven: tests
})();
