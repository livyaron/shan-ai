/* Load-module motion: 3D entrance of every card, tilt on the small cards, and
 * "press a graph to enlarge it" — a 3D lift into a full-screen view.
 *
 * GSAP 3 (+ ScrollTrigger) and vanilla-tilt are vendored in /static/vendor.
 * Config comes from <body data-zoom="selectors" data-tilt="selectors">.
 * The enlarged view is a clone: its SVG scales with its viewBox, so text and
 * lines grow crisp; the page's own chart (and its handlers) stays in place.
 * prefers-reduced-motion: no entrance, no tilt, the enlarge opens at once.
 */
(function () {
    'use strict';
    // the load screens' manual switch (_load_ui.html) counts as reduced motion too
    const REDUCED = matchMedia('(prefers-reduced-motion: reduce)').matches || (window.LDUI && window.LDUI.reduced());
    const G = window.gsap;
    const body = document.body;
    const ZOOM = body.dataset.zoom || '';
    // data-tilt-cards, never data-tilt: vanilla-tilt auto-inits every [data-tilt] — on <body> it tilted the whole page on hover
    const TILT = body.dataset.tiltCards || '';
    // what a click must not hijack: links, controls, list rows, the charts' own hit areas
    const INTERACTIVE = 'a,button,input,select,textarea,summary,label,details > summary,tr.c-row,.chip-n,' +
        '[style*="cursor:pointer"],[style*="cursor: pointer"],.zoom-btn';

    if (G && window.ScrollTrigger) G.registerPlugin(window.ScrollTrigger);

    // ---- 3D entrance: cards rise out of depth as they scroll in
    function entrance(root) {
        if (REDUCED || !G || body.dataset.entrance === 'off') return;
        const items = (root || document).querySelectorAll('.card-x, .panel, .kpi, .mc, .sc');
        items.forEach(el => { if (!el.dataset.in) { el.dataset.in = '1'; G.set(el, { transformPerspective: 1100, transformOrigin: '50% 100%' }); } });
        const fresh = [...items].filter(el => el.dataset.in === '1');
        fresh.forEach(el => { el.dataset.in = '2'; });
        if (!fresh.length) return;
        if (window.ScrollTrigger) {
            window.ScrollTrigger.batch(fresh, {
                start: 'top 92%', once: true,
                onEnter: batch => G.fromTo(batch, { opacity: 0, rotateX: 16, y: 46, z: -140 },
                    { opacity: 1, rotateX: 0, y: 0, z: 0, duration: .9, ease: 'power3.out', stagger: .06, clearProps: 'transform' }),
            });
        } else {
            G.fromTo(fresh, { opacity: 0, rotateX: 16, y: 46 }, { opacity: 1, rotateX: 0, y: 0, duration: .8, stagger: .05, clearProps: 'transform' });
        }
    }

    // ---- tilt on the small cards
    function tilt(root) {
        if (REDUCED || !window.VanillaTilt || !TILT) return;
        (root || document).querySelectorAll(TILT).forEach(el => {
            if (el.vanillaTilt) return;
            // the load screens (_load_ui.html): a slight spring tilt, no glare (display recommendations 2026-12-04)
            window.VanillaTilt.init(el, window.LDUI
                ? { max: 4, speed: 400, perspective: 900, glare: false, scale: 1.015, easing: 'cubic-bezier(.34,1.56,.64,1)' }
                : { max: 7, speed: 600, perspective: 900, glare: true, 'max-glare': .14, scale: 1.02 });
        });
    }

    // ---- enlarge: the live graph moves into a full-screen stage and redraws
    // there at the stage's size (handlers, hover and lists keep working); a page
    // may instead draw a dedicated big version: window.Load3D.drawer(el, host)
    // returns true when it drew. Closing puts the element back and redraws.
    let overlay = null, current = null, placeholder = null;
    const redraw = () => window.dispatchEvent(new Event('resize'));
    function close() {
        if (!overlay) return;
        const ov = overlay, card = ov.querySelector('.zoom-card');
        overlay = null;
        document.removeEventListener('keydown', onKey);
        let closed = false;
        const done = () => {
            if (closed) return; closed = true;
            if (placeholder && current) { placeholder.replaceWith(current); current.classList.remove('zoom-live'); current.style.width = ''; }
            placeholder = null; current = null;
            ov.remove(); body.classList.remove('zoom-open');
            if (window.Load3D.onClose) window.Load3D.onClose();
            redraw();
        };
        if (REDUCED || !G) return done();
        G.to(ov, { opacity: 0, duration: .3 });
        G.to(card, { scale: .92, y: 30, opacity: 0, duration: .3, ease: 'power2.in', onComplete: done });
        setTimeout(done, 600);   // a tab in the background pauses the animation — close anyway
    }
    function onKey(e) { if (e.key === 'Escape') close(); }
    function open(el) {
        if (overlay) return;
        const ov = document.createElement('div'); ov.className = 'zoom-ov'; overlay = ov;
        const card = document.createElement('div'); card.className = 'zoom-card';
        const x = document.createElement('button'); x.className = 'zoom-x'; x.type = 'button'; x.textContent = '✕'; x.setAttribute('aria-label', 'סגירה');
        const host = document.createElement('div'); host.className = 'zoom-host';
        card.appendChild(x); card.appendChild(host); ov.appendChild(card);
        // on <html>, not <body>: the page transition leaves a transform on <body>,
        // and a transformed ancestor turns position:fixed into position:absolute
        document.documentElement.appendChild(ov); body.classList.add('zoom-open');
        ov.addEventListener('click', e => { if (e.target === ov || e.target === x) close(); });
        document.addEventListener('keydown', onKey);
        // the graph moves into the stage at a narrower layout width, redraws there
        // (the pages' resize handlers), and is magnified as a whole with a scale
        // transform — text, marks and spacing grow together. A transform, not
        // CSS zoom: zoom measures and paints differently across browsers.
        const hgt = el.offsetHeight;
        current = el; placeholder = document.createComment('zoom');
        const sizer = document.createElement('div'); sizer.className = 'zoom-sizer';
        const scaler = document.createElement('div'); scaler.className = 'zoom-scale';
        sizer.appendChild(scaler); host.appendChild(sizer);
        el.replaceWith(placeholder); el.classList.add('zoom-live'); scaler.appendChild(el);
        const aw = host.clientWidth - 8, ah = host.clientHeight - 8;
        const fit = f => {
            el.style.width = Math.floor(aw / f) + 'px';
            scaler.style.transform = 'scale(' + f.toFixed(3) + ')';
            sizer.style.width = aw + 'px'; sizer.style.height = Math.ceil(el.offsetHeight * f) + 'px';
        };
        const f = Math.max(1, Math.min(2.2, ah / Math.max(1, hgt)));
        fit(f); redraw();
        // after the redraw: the new drawing's height decides the final scale
        setTimeout(() => { if (current !== el) return;
            fit(Math.max(1, Math.min(f, ah / Math.max(1, el.offsetHeight)))); }, 350);
        if (REDUCED || !G) return;
        G.fromTo(ov, { opacity: 0 }, { opacity: 1, duration: .3 });
        G.fromTo(card, { scale: .86, y: 40, opacity: 0 }, { scale: 1, y: 0, opacity: 1, duration: .55, ease: 'expo.out', clearProps: 'transform' });
    }
    function arm(root) {
        if (!ZOOM && !document.querySelector('[data-zoom-me]')) return;
        (root || document).querySelectorAll(ZOOM || '[data-zoom-me]').forEach(el => {
            if (el.dataset.zoomArmed || el.closest('.zoom-ov')) return;
            el.dataset.zoomArmed = '1';
            el.classList.add('zoomable');
            const b = document.createElement('button');
            b.type = 'button'; b.className = 'zoom-btn'; b.textContent = '⤢'; b.title = 'הגדלה'; b.setAttribute('aria-label', 'הגדלת הגרף');
            b.addEventListener('click', e => { e.stopPropagation(); open(el); });
            el.appendChild(b);
            el.addEventListener('click', e => {
                if (el.closest('.zoom-ov') || e.target.closest(INTERACTIVE)) return;
                if (window.getSelection && String(window.getSelection())) return;
                e.stopPropagation();            // a graph inside a card opens itself, not its card
                open(el);
            });
        });
    }

    function all(root) { arm(root); tilt(root); entrance(root); }
    document.addEventListener('DOMContentLoaded', () => all());
    if (document.readyState !== 'loading') all();
    // the pages redraw their charts (filters, scenarios, resize): arm what is new
    let pend = 0;
    new MutationObserver(() => { clearTimeout(pend); pend = setTimeout(() => all(), 120); })
        .observe(document.querySelector('.wrap') || body, { childList: true, subtree: true });
    window.Load3D = Object.assign(window.Load3D || {}, { open, close, refresh: all, isOpen: () => !!overlay });
})();
