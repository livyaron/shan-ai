/* Load-module 3D backdrop: the substation model (substation.glb) as a slow,
 * glowing hologram behind the pages — wireframe edges, a scan ring sweeping
 * the yard, energy motes rising, the camera drifting with the cursor.
 *
 * Decoration only: it never shows a number. Pauses when the tab is hidden;
 * prefers-reduced-motion draws one still frame. three@0.169.0 resolves through
 * the page's import map, like substation_twin.js.
 */
const canvas = document.getElementById('load3d-bg');
const REDUCED = matchMedia('(prefers-reduced-motion: reduce)').matches;
const SMALL = matchMedia('(max-width: 700px)').matches;

async function start() {
    if (!canvas) return;
    document.documentElement.appendChild(canvas);   // out of <body>'s transform, so it stays fixed
    let T, GLTFLoader, MeshoptDecoder, EffectComposer, RenderPass, UnrealBloomPass, OutputPass;
    try {
        [T, { GLTFLoader }, { MeshoptDecoder }, { EffectComposer }, { RenderPass }, { UnrealBloomPass }, { OutputPass }] = await Promise.all([
            import('three'),
            import('three/addons/loaders/GLTFLoader.js'),
            import('three/addons/libs/meshopt_decoder.module.js'),
            import('three/addons/postprocessing/EffectComposer.js'),
            import('three/addons/postprocessing/RenderPass.js'),
            import('three/addons/postprocessing/UnrealBloomPass.js'),
            import('three/addons/postprocessing/OutputPass.js'),
        ]);
    } catch (e) { return; }            // no CDN → the page stays flat, nothing breaks

    let renderer;
    try { renderer = new T.WebGLRenderer({ canvas, antialias: false, alpha: true, powerPreference: 'low-power' }); }
    catch (e) { return; }
    renderer.setPixelRatio(Math.min(devicePixelRatio, SMALL ? 1 : 1.25));
    const scene = new T.Scene();
    scene.fog = new T.FogExp2(0x070b12, 0.0042);
    const camera = new T.PerspectiveCamera(38, 1, 1, 2000);
    const composer = new EffectComposer(renderer);
    composer.addPass(new RenderPass(scene, camera));
    const bloom = new UnrealBloomPass(new T.Vector2(1, 1), 0.85, 0.6, 0.1);
    composer.addPass(bloom);
    composer.addPass(new OutputPass());

    const size = () => {
        const w = innerWidth, h = innerHeight;
        renderer.setSize(w, h, false); composer.setSize(w, h); bloom.setSize(w, h);
        camera.aspect = w / h; camera.updateProjectionMatrix();
    };
    size(); addEventListener('resize', size);

    const rig = new T.Group(); scene.add(rig);
    const CYAN = 0x38bdf8, VIOLET = 0x8b9cf4;

    // the yard as a hologram: faint solids + bright edges
    try {
        const gltf = await new GLTFLoader().setMeshoptDecoder(MeshoptDecoder).loadAsync('/static/models/substation.glb');
        const root = gltf.scene;
        const box = new T.Box3().setFromObject(root), c = box.getCenter(new T.Vector3()), s = box.getSize(new T.Vector3());
        const k = 160 / Math.max(s.x, s.z);
        root.scale.setScalar(k); root.position.set(-c.x * k, -box.min.y * k, -c.z * k);
        const ghost = new T.MeshBasicMaterial({ color: 0x0e2a44, transparent: true, opacity: 0.35, depthWrite: false });
        const edge = new T.LineBasicMaterial({ color: CYAN, transparent: true, opacity: 0.55 });
        root.traverse(o => {
            if (!o.isMesh) return;
            o.material = ghost;
            const e = new T.LineSegments(new T.EdgesGeometry(o.geometry, 28), edge);
            e.position.copy(o.position); e.quaternion.copy(o.quaternion); e.scale.copy(o.scale);
            o.parent.add(e);
        });
        rig.add(root);
    } catch (e) { /* the grid and motes still run */ }

    // ground grid + a scan ring that sweeps outwards
    const grid = new T.GridHelper(420, 42, VIOLET, 0x13314f);
    grid.material.transparent = true; grid.material.opacity = 0.35; rig.add(grid);
    const ring = new T.Mesh(new T.RingGeometry(0.96, 1, 96), new T.MeshBasicMaterial({ color: CYAN, transparent: true, opacity: 0.6, side: T.DoubleSide }));
    ring.rotation.x = -Math.PI / 2; ring.position.y = 0.3; rig.add(ring);

    // energy motes
    const N = SMALL ? 260 : 600, pos = new Float32Array(N * 3), speed = new Float32Array(N);
    for (let i = 0; i < N; i++) {
        pos[i * 3] = (Math.random() - .5) * 260; pos[i * 3 + 1] = Math.random() * 90; pos[i * 3 + 2] = (Math.random() - .5) * 260;
        speed[i] = 0.05 + Math.random() * 0.18;
    }
    const pg = new T.BufferGeometry(); pg.setAttribute('position', new T.BufferAttribute(pos, 3));
    const motes = new T.Points(pg, new T.PointsMaterial({ color: CYAN, size: 1.1, transparent: true, opacity: 0.8,
        blending: T.AdditiveBlending, depthWrite: false }));
    rig.add(motes);

    let mx = 0, my = 0;
    addEventListener('pointermove', e => { mx = e.clientX / innerWidth - .5; my = e.clientY / innerHeight - .5; }, { passive: true });

    const clock = new T.Clock();
    function frame() {
        const t = clock.getElapsedTime();
        rig.rotation.y = t * 0.035;
        const r = 230 + Math.sin(t * 0.1) * 12;
        camera.position.set(Math.sin(-0.6 + mx * 0.4) * r, 95 - my * 40 + Math.sin(t * 0.2) * 4, Math.cos(-0.6 + mx * 0.4) * r);
        camera.lookAt(0, 18, 0);
        const sweep = (t * 0.12) % 1;
        ring.scale.setScalar(10 + sweep * 190); ring.material.opacity = 0.65 * (1 - sweep);
        const p = pg.attributes.position.array;
        for (let i = 0; i < N; i++) { p[i * 3 + 1] += speed[i]; if (p[i * 3 + 1] > 95) p[i * 3 + 1] = 0; }
        pg.attributes.position.needsUpdate = true;
        composer.render();
    }
    canvas.classList.add('on');
    if (REDUCED) { frame(); return; }
    let raf = 0;
    const loop = () => { frame(); raf = requestAnimationFrame(loop); };
    document.addEventListener('visibilitychange', () => {
        if (document.hidden) cancelAnimationFrame(raf); else { clock.getDelta(); loop(); }
    });
    loop();
}
start();
