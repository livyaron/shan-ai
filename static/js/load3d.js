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
    const REDUCED = matchMedia('(prefers-reduced-motion: reduce)').matches;
    const G = window.gsap;
    const body = document.body;
    const ZOOM = body.dataset.zoom || '';
    const TILT = body.dataset.tilt || '';
    // what a click must not hijack: links, controls, list rows, the charts' own hit areas
    const INTERACTIVE = 'a,button,input,select,textarea,summary,label,details > summary,tr.c-row,.chip-n,' +
        '[style*="cursor:pointer"],[style*="cursor: pointer"],.zoom-btn';

    if (G && window.ScrollTrigger) G.registerPlugin(window.ScrollTrigger);

    // ---- 3D entrance: cards rise out of depth as they scroll in
    function entrance(root) {
        if (REDUCED || !G) return;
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
            window.VanillaTilt.init(el, { max: 7, speed: 600, perspective: 900, glare: true, 'max-glare': .14, scale: 1.02 });
        });
    }

    // ---- enlarge
    let overlay = null, current = null;
    function close() {
        if (!overlay) return;
        const ov = overlay, card = ov.querySelector('.zoom-card'), from = current;
        overlay = null; current = null;
        document.removeEventListener('keydown', onKey);
        const done = () => { ov.remove(); body.classList.remove('zoom-open'); };
        if (REDUCED || !G || !from || !document.body.contains(from)) return done();
        const r = from.getBoundingClientRect(), c = card.getBoundingClientRect();
        G.to(ov, { backgroundColor: 'rgba(4,8,14,0)', backdropFilter: 'blur(0px)', duration: .35 });
        G.to(card, { x: r.left - c.left, y: r.top - c.top, scaleX: r.width / c.width, scaleY: r.height / c.height,
            rotateY: -10, opacity: .4, duration: .45, ease: 'power3.in', onComplete: done });
    }
    function onKey(e) { if (e.key === 'Escape') close(); }
    function open(el) {
        if (overlay) close();
        current = el;
        const ov = document.createElement('div'); ov.className = 'zoom-ov'; overlay = ov;
        const card = document.createElement('div'); card.className = 'zoom-card';
        const x = document.createElement('button'); x.className = 'zoom-x'; x.type = 'button'; x.textContent = '✕'; x.setAttribute('aria-label', 'סגירה');
        const clone = el.cloneNode(true);
        clone.removeAttribute('id'); clone.querySelectorAll('[id]').forEach(n => n.removeAttribute('id'));
        clone.querySelectorAll('.zoom-btn').forEach(n => n.remove());
        // a picture to read, not a second form: edits happen on the page itself
        clone.querySelectorAll('input,select,textarea,button').forEach(n => { n.disabled = true; });
        clone.querySelectorAll('details').forEach(n => { n.open = true; });
        clone.style.transform = ''; clone.style.opacity = '1';
        clone.querySelectorAll('svg').forEach(s => { s.style.width = '100%'; s.style.height = 'auto'; s.removeAttribute('width'); s.removeAttribute('height'); });
        card.appendChild(x); card.appendChild(clone); ov.appendChild(card);
        // on <html>, not <body>: the page transition leaves a transform on <body>,
        // and a transformed ancestor turns position:fixed into position:absolute
        document.documentElement.appendChild(ov); body.classList.add('zoom-open');
        ov.addEventListener('click', e => { if (e.target === ov || e.target === x) close(); });
        document.addEventListener('keydown', onKey);
        if (REDUCED || !G) return;
        const r = el.getBoundingClientRect(), c = card.getBoundingClientRect();
        G.fromTo(ov, { backgroundColor: 'rgba(4,8,14,0)', backdropFilter: 'blur(0px)' },
            { backgroundColor: 'rgba(4,8,14,.78)', backdropFilter: 'blur(6px)', duration: .4 });
        G.fromTo(card, { x: r.left - c.left, y: r.top - c.top, scaleX: r.width / c.width, scaleY: r.height / c.height,
                         rotateY: 14, rotateX: -6, opacity: .6, transformPerspective: 1400, transformOrigin: '50% 50%' },
            { x: 0, y: 0, scaleX: 1, scaleY: 1, rotateY: 0, rotateX: 0, opacity: 1, duration: .7, ease: 'expo.out' });
    }
    function arm(root) {
        if (!ZOOM) return;
        (root || document).querySelectorAll(ZOOM).forEach(el => {
            if (el.dataset.zoomArmed) return;
            el.dataset.zoomArmed = '1';
            el.classList.add('zoomable');
            const b = document.createElement('button');
            b.type = 'button'; b.className = 'zoom-btn'; b.textContent = '⤢'; b.title = 'הגדלה'; b.setAttribute('aria-label', 'הגדלת הגרף');
            b.addEventListener('click', e => { e.stopPropagation(); open(el); });
            el.appendChild(b);
            el.addEventListener('click', e => {
                if (e.target.closest(INTERACTIVE)) return;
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
    window.Load3D = { open, close, refresh: all };
})();
