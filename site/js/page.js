/* Odysseus — la page : le défilement conduit le voyage, les commandes agissent sur la mer.
   Si l'on préfère moins de mouvement : les mêmes tableaux, immobiles. Sans WebGL 2, ou sur une carte graphique simulée : des cartes postales. */
'use strict';

(() => {
  const $ = (q, el = document) => el.querySelector(q), $$ = (q, el = document) => [...el.querySelectorAll(q)];
  const root = document.documentElement, chapters = $$('.chapter'), canvas = $('#sea'), query = new URLSearchParams(location.search);
  const quiet = matchMedia('(prefers-reduced-motion: reduce)').matches;
  const upright = matchMedia('(max-width: 720px), (max-aspect-ratio: 1)'), roomy = matchMedia('(min-width: 900px) and (min-aspect-ratio: 1)'); /* comme dans site.css */
  let voyage = null, spans = [], running = false, at = 0, calmed = false, refresh = () => {}; /* at : où l'on en est ; refresh : à appeler quand l'image ne se refait pas toute seule */

  /* ---------- où en est-on du voyage : un nombre par défilement */
  const measure = () => {
    const y = scrollY, h = innerHeight;
    spans = chapters.map(c => { const r = c.getBoundingClientRect(); return [r.top + y, Math.max(r.top + y, r.bottom + y - h)]; });
    spans[0][0] = 0;
    fit();
  };
  const whereabouts = () => {
    const y = scrollY;
    for (let k = 0; k < spans.length; k++) {
      if (y < spans[k][0]) return k - 1 + clamp((y - spans[k - 1][1]) / (spans[k][0] - spans[k - 1][1]));
      if (y <= spans[k][1]) return k;
    }
    return spans.length - 1;
  };

  /* ---------- la route : un point par chapitre, et le bateau */
  const route = $('.route'), last = chapters.length - 1;
  route.innerHTML = chapters.map((c, i) => `<a href="#${c.id}" style="top:${i / last * 100}%"><span>${c.dataset.name}</span></a>`).join('') +
    '<svg viewBox="0 0 24 24" aria-hidden="true"><path fill="#fff" d="M2 12.5 8 14l4-10 4 10 6-1.5L18 19H6z"/><path fill="#a9c6f1" d="M12 4v10h4zM8 14l4 2 4-2-4 1z"/></svg>';
  const boat = $('svg', route);

  /* ---------- onglets : la même vue partout où elle est proposée */
  for (const name of new Set($$('[data-tabs]').map(b => b.dataset.tabs))) {
    const bars = $$(`[data-tabs="${name}"]`), panel = $(`[data-panel="${name}"]`);
    const choose = view => {
      for (const b of bars.flatMap(bar => $$('[role=tab]', bar))) {
        const on = b.dataset.view === view;
        b.setAttribute('aria-selected', on);
        b.tabIndex = on ? 0 : -1;
      }
      for (const img of $$('img', panel)) img.classList.toggle('on', img.dataset.for === view);
      if (name === 'views' && voyage) voyage.arrange(+view);
      refresh();
    };
    for (const bar of bars) {
      const tabs = $$('[role=tab]', bar);
      bar.addEventListener('click', e => { const b = e.target.closest('[role=tab]'); if (b) choose(b.dataset.view); });
      bar.addEventListener('keydown', e => {
        const step = { ArrowRight: 1, ArrowLeft: -1 }[e.key], i = tabs.indexOf(document.activeElement);
        if (!step || i < 0) return;
        const b = tabs[(i + step + tabs.length) % tabs.length];
        b.focus();
        choose(b.dataset.view);
        e.preventDefault();
      });
    }
    choose($('[aria-selected=true]', bars[0]).dataset.view);
  }

  /* ---------- copier les deux commandes */
  const copy = $('#copy');
  copy.addEventListener('click', async () => {
    const text = $('.terminal code').textContent.replace(/^\$ /gm, '');
    try { await navigator.clipboard.writeText(text); } catch (e) {
      const area = Object.assign(document.createElement('textarea'), { value: text });
      document.body.append(area);
      area.select();
      document.execCommand('copy');
      area.remove();
    }
    copy.textContent = 'Copied';
    setTimeout(() => { copy.textContent = 'Copy'; }, 1800);
  });

  /* ---------- clair ou sombre : la poignée déplace la coupure, et le soleil */
  const compare = $('.compare'), sun = $('input', compare);
  const slide = () => {
    compare.style.setProperty('--cut', 100 - sun.value + '%');
    if (voyage) voyage.themeAt = sun.value / 100;
    refresh();
  };
  sun.addEventListener('input', slide);
  slide();

  /* ---------- Ctrl+Z */
  const note = $('.undone');
  let hide = 0;
  const say = text => {
    note.textContent = text;
    note.classList.add('on');
    clearTimeout(hide);
    hide = setTimeout(() => note.classList.remove('on'), 3200);
  };
  const calm = $('#calm span');
  const storm = on => {
    calmed = !on;
    if (voyage) voyage.calmAt = +calmed;
    calm.textContent = on ? 'Undo the storm' : 'Bring the storm back';
    refresh();
  };
  const undo = () => {
    if (running && voyage.recall()) say('Boat called back');
    else if (Math.abs(at - 7) < .5) {
      if (running && !calmed) voyage.rewind(2.2);
      storm(calmed);
      say(calmed ? 'The storm never happened' : 'Storm restored');
    } else if (running) { voyage.rewind(); say('Undone'); }
  };
  addEventListener('keydown', e => {
    if (!(e.ctrlKey || e.metaKey) || e.altKey || e.key.toLowerCase() !== 'z') return;
    e.preventDefault();
    if (!e.shiftKey) undo();
    else if (Math.abs(at - 7) < .5 && calmed) { storm(true); say('Storm restored'); }
  });
  for (const b of $$('[data-undo]')) b.addEventListener('click', undo);

  /* ---------- la fenêtre se relève en arrivant, et suit un peu la souris */
  const windows = $$('.deck .window, .gallery .window'), pointer = [0, 0];
  const tilt = () => {
    const h = innerHeight;
    for (const w of windows) {
      const host = w.parentElement, r = host.getBoundingClientRect();
      if (r.bottom < -80 || r.top > h + 80) continue;
      const late = clamp((r.top + r.height * .35 - h * .62) / (h * .45));
      w.style.setProperty('--rx', (late * 34 - pointer[1] * 1.6).toFixed(2) + 'deg');
      w.style.setProperty('--ry', (pointer[0] * 2.4).toFixed(2) + 'deg');
      w.style.setProperty('--y', (late * 4).toFixed(2) + 'rem');
    }
  };

  /* ---------- les naufrages : on arrive devant une flotte, et ses bateaux perdus chavirent */
  const wreck = new IntersectionObserver(all => { for (const { isIntersecting, target } of all) if (isIntersecting) { target.classList.add('seen'); wreck.unobserve(target); } }, { threshold: .8 });
  for (const dl of $$('.trials dl')) wreck.observe(dl);

  /* ---------- 100 500 fichiers */
  const count = $('#count'), watch = $('#watch');
  let opened = false;
  const open = () => { voyage.lights = 0; opened = true; };
  $('#again').addEventListener('click', () => { if (voyage) open(); });
  const tally = () => {
    const there = Math.abs(voyage.s - 5) < .32;
    if (there && !opened) open();
    if (!there && Math.abs(voyage.s - 5) > .75) opened = false;
    voyage.lightsOn = opened;
    if (!opened) return;
    const k = clamp(voyage.lights), n = Math.round(k * 100500).toLocaleString('en-US');
    if (count.textContent !== n) count.textContent = n;
    const t = k < 1 ? k.toFixed(1) + ' s' : 'about 1 second';
    if (watch.textContent !== t) watch.textContent = t;
  };

  /* ---------- la constellation : chaque nom à côté de son étoile */
  const crew = $('.kin'), kin = $$('.kin li').map(li => [li, +li.dataset.star]);
  for (const [li, i] of kin) {
    li.classList.toggle('west', [4, 5, 6, 8, 9].includes(i));
    for (const [event, star] of [['pointerenter', i], ['pointerleave', -1], ['focusin', i]]) li.addEventListener(event, () => { if (voyage) { voyage.pick = star; refresh(); } });
  }
  const label = () => {
    if (voyage.s < 11.3) return;
    if (!roomy.matches) { crew.style.opacity = ''; for (const [li] of kin) li.style.transform = ''; return; }
    const top = chapters[12].getBoundingClientRect().top;
    crew.style.opacity = smooth(11.6, 11.85, voyage.s); /* les noms viennent avec les étoiles, une fois l'éblouissement passé */
    for (const [li, i] of kin) { const [x, y] = voyage.kinAt(i); li.style.transform = `translate(${x.toFixed(1)}px, ${(y - top).toFixed(1)}px)`; }
  };

  /* ---------- de l'huile sur la mer : là où un texte passe, les vagues se calment et l'image s'assombrit (« calm » dans shaders.js) */
  const words = $$('.afloat').map(e => ({ e, at: [0, 0, 0, 0], side: e.parentNode.className === 'lead' && ['left', 'right'].find(c => e.closest('.chapter').classList.contains(c)) }));
  const fit = () => { /* un bloc est plus large que ses lignes : ce qui dépasse du texte */
    const range = document.createRange();
    for (const w of words) {
      const r = w.e.getBoundingClientRect(), walk = document.createTreeWalker(w.e, NodeFilter.SHOW_TEXT), box = [Infinity, Infinity, -Infinity, -Infinity];
      for (let t; (t = walk.nextNode());) {
        range.selectNodeContents(t);
        for (const q of range.getClientRects()) { box[0] = Math.min(box[0], q.left); box[1] = Math.min(box[1], q.top); box[2] = Math.max(box[2], q.right); box[3] = Math.max(box[3], q.bottom); }
      }
      w.at = [box[0] - r.left, box[1] - r.top, box[2] - r.left, box[3] - r.top];
    }
  };
  const oil = () => {
    const w = canvas.clientWidth, h = canvas.clientHeight, up = upright.matches, out = voyage.words.fill(9); /* l'image dépasse la fenêtre tant qu'un téléphone montre sa barre d'adresse */
    let n = 0, pond = 0;
    for (const { e, side, at: [x0, y0, x1, y1] } of words) {
      const r = e.getBoundingClientRect(), a = (r.left + x0) / w, b = (r.left + x1) / w, top = 1 - (r.top + y0) / h, end = 1 - (r.top + y1) / h; /* de 0 à 1, vers le haut */
      if (n === 40 || end > 1.2 || top < -.2 || !r.width || (e === crew && roomy.matches)) continue;
      out.set(up ? [-1, end - 2 * smooth(.55, .25, end), 2, top, 1, .09] /* écran debout : calme jusqu'en bas, tant que le texte y est */
        : side === 'left' ? [-1, end, lerp(b, a, .22), top, .07 + (b - a) * .22, .6] /* texte sur le côté : tout ce côté */
        : side === 'right' ? [lerp(a, b, .1), end, 2, top, .15 + (b - a) * .1, .6]
        : e.matches('footer') ? [-1, end, b, top, .08, .08]
        : [-1, end, 2, top, 1, .16], n); /* sinon, toute une bande : comme sur une photo, c'est une distance qui devient floue */
      if (up && out[n + 1] <= 0) pond = Math.max(pond, Math.min(top, 1));
      n += 8;
    }
    voyage.pond = voyage.still ? 0 : pond; /* immobile, la mer n'est dessinée qu'une fois : en entier */
  };

  /* ---------- une image de la page */
  const deck = $$('.deck, .trials, .oaths, .manifest, .gallery, .figures'), bar = $('.bar');
  const texts = $$('.lead > *, .points, .trials, .oaths, .manifest, .window, .tabs, .ways, .figures, footer');
  const read = () => {
    const h = innerHeight;
    at = whereabouts();
    boat.style.top = at / last * 100 + '%';
    let dim = 0;
    for (const d of deck) {
      const r = d.getBoundingClientRect();
      if (r.bottom < 0 || r.top > h) continue;
      const seen = (Math.min(r.bottom, h) - Math.max(r.top, 0)) / Math.min(h * .72, r.height);
      dim = Math.max(dim, clamp(seen * 1.25 - .2) * (d.classList.contains('figures') ? .55 : .8));
    }
    if (voyage) oil();
    bar.classList.toggle('over', texts.some(e => { const r = e.getBoundingClientRect(); return r.top < 78 && r.bottom > 4; }));
    return [at, dim];
  };

  /* trop lent ? une image un peu moins fine ; si l'on n'y gagne rien (écran à 30 images par seconde), on la rend ;
     toujours beaucoup trop lent (très vieille carte graphique) ? les tableaux s'arrêtent */
  const pace = { skip: 1200, frames: 0, total: 0, was: 0, back: 1, stuck: 0, done: false }; /* skip : les premières images préparent la carte graphique, elles ne comptent pas */
  const giveUp = () => { pace.done = true; if (query.get('3d') !== 'live') settle(voyage); };
  const temper = ms => {
    if (pace.done) return;
    if (ms > 400) { if (++pace.stuck > 6) giveUp(); return; }
    pace.stuck = 0;
    if (pace.skip > 0) { pace.skip -= ms; return; }
    pace.total += ms;
    if (++pace.frames < 50 && pace.total < 1600) return;
    const mean = pace.total / pace.frames, gain = !pace.was || mean < pace.was * .92;
    pace.frames = pace.total = 0; pace.skip = 200;
    if (mean > 24 && gain && voyage.scale > .5) {
      pace.was = mean; pace.back = voyage.scale;
      voyage.scale = Math.max(.5, voyage.scale * clamp(Math.sqrt(17 / mean), .62, .88));
    } else if (mean > 90) return giveUp();
    else if (!gain) { voyage.scale = pace.back; pace.done = true; }
    else { pace.was = 0; return; }
    voyage.resize();
  };

  let before = 0, turn = 0;
  const tick = now => {
    if (!running) return;
    requestAnimationFrame(tick);
    const ms = now - before;
    before = now;
    [voyage.goal, voyage.dimAt] = read();
    voyage.step(Math.min(ms / 1000, .05));
    if (voyage.dim < .6 || (turn ^= 1)) voyage.draw(); /* floue derrière ce qu'on lit : une image sur deux suffit */
    tally();
    label();
    tilt();
    temper(ms);
  };

  /* ---------- le voyage, animé */
  const sail = v => {
    root.classList.add('deep', 'live');
    const run = () => {
      const on = !document.hidden && voyage === v && !v.still;
      if (on === running) return;
      running = on;
      if (on) { before = performance.now(); pace.skip = Math.max(pace.skip, 300); requestAnimationFrame(tick); }
    };
    document.addEventListener('visibilitychange', run);
    addEventListener('resize', () => { if (voyage === v) v.resize(); measure(); });
    addEventListener('pointermove', e => {
      if (e.pointerType === 'touch') return;
      pointer[0] = e.clientX / innerWidth * 2 - 1; pointer[1] = e.clientY / innerHeight * 2 - 1;
      v.mouse = [pointer[0], -pointer[1]];
    }, { passive: true });
    addEventListener('click', e => {
      if (e.defaultPrevented || v.dim > .3 || e.target.closest('a, button, input, .window, .manifest, .terminal, kbd') || String(getSelection())) return;
      v.touch(e.clientX, e.clientY);
    });
    /* une image fixe et toujours la même, pour les captures : voyage.pose(47) */
    v.pose = T => {
      running = false;
      [v.goal, v.dimAt] = read();
      Object.assign(v, { s: v.goal, dim: v.dimAt, T, clock: T, lights: 1.2, theme: v.themeAt, calm: v.calmAt, intro: 1, hearth: 0, dazzle: 0 });
      v.view.p = 1;
      opened = true;
      v.step(0);
      v.draw();
      tally();
      label();
      tilt();
    };
    window.voyage = v;
    if (!query.has('pose')) run();
  };

  /* ---------- moins de mouvement : les mêmes tableaux, immobiles, qui se fondent l'un dans l'autre */
  const settle = v => {
    running = false;
    v.still = true;
    v.scale = Math.min(devicePixelRatio, 1.5);
    v.resize();
    root.classList.remove('live');
    root.classList.add('deep');
    const ghost = Object.assign(document.createElement('canvas'), { id: 'ghost' });
    canvas.after(ghost);
    let shown = -1, asked = 0, stale = true;
    const paint = () => {
      asked = 0;
      if (voyage !== v) return;
      const [s, dim] = read(), k = Math.round(s);
      if (!stale && k === shown && Math.abs(dim - v.dim) < .08) return v.finish(); /* seule l'ombre sous le texte a bougé */
      stale = false;
      if (shown >= 0 && k !== shown) {
        v.draw();
        ghost.width = canvas.width; ghost.height = canvas.height;
        ghost.getContext('2d').drawImage(canvas, 0, 0);
        ghost.className = 'on';
        requestAnimationFrame(() => requestAnimationFrame(() => { ghost.className = ''; }));
      }
      shown = v.goal = k;
      v.dimAt = dim;
      v.lightsOn = true;
      v.step(9);
      v.draw();
      label();
    };
    const ask = () => { asked ||= requestAnimationFrame(paint); };
    refresh = () => { stale = true; ask(); };
    addEventListener('scroll', ask, { passive: true });
    addEventListener('resize', () => { if (voyage !== v) return; v.resize(); measure(); refresh(); });
    refresh();
  };

  /* ---------- pas de 3D ici : des cartes postales */
  const postcards = () => {
    const box = $('#cards');
    root.classList.remove('deep', 'live');
    root.classList.add('flat');
    canvas.remove();
    let shown = '';
    const name = k => String(k).padStart(2, '0') + (k === 7 && calmed ? 'b' : '');
    const show = () => {
      const [, dim] = read(), k = Math.round(at), now = name(k);
      box.style.setProperty('--dim', dim.toFixed(2));
      if (now === shown) return;
      shown = now;
      for (const n of [now, name(Math.min(k + 1, last))]) if (!$(`[data-card="${n}"]`, box)) {
        const img = Object.assign(new Image(), { alt: '', decoding: 'async', src: `img/voyage/${n}.webp` });
        img.dataset.card = n;
        box.append(img);
      }
      box.dataset.side = ['left', 'right', 'low', 'high', 'centre'].find(c => chapters[k].classList.contains(c)) || '';
      for (const img of $$('img', box)) img.classList.toggle('on', img.dataset.card === now);
    };
    refresh = show;
    addEventListener('scroll', show, { passive: true });
    addEventListener('resize', () => { measure(); show(); });
    show();
  };

  /* ?3d : la 3D même sur une carte graphique simulée ; ?3d=live : animée, si lent que ce soit ; ?3d=still : les tableaux immobiles */
  const start = async () => {
    measure();
    new ResizeObserver(measure).observe(document.body);
    const forced = query.get('3d'), calmly = forced === 'still' || (quiet && forced === null);
    const probe = document.createElement('canvas').getContext('webgl2', { failIfMajorPerformanceCaveat: forced === null });
    if (!probe) throw new Error('pas de WebGL 2');
    const info = probe.getExtension('WEBGL_debug_renderer_info'), who = String(probe.getParameter(info ? info.UNMASKED_RENDERER_WEBGL : probe.RENDERER));
    probe.getExtension('WEBGL_lose_context')?.loseContext();
    if (forced === null && /swiftshader|llvmpipe|softpipe|software|basic render/i.test(who)) throw new Error('carte graphique simulée');
    const v = new Voyage(canvas, { small: Math.min(innerWidth, innerHeight) < 620, still: calmly });
    canvas.addEventListener('webglcontextlost', e => { e.preventDefault(); running = false; voyage = null; postcards(); });
    await v.load();
    measure();
    v.s = v.goal = whereabouts();
    voyage = v;
    slide();
    storm(!calmed);
    v.arrange(+$('[data-tabs=views] [aria-selected=true]').dataset.view);
    read(); /* la première image a déjà sa zone calme */
    v.step(.001);
    v.draw();
    (calmly ? settle : sail)(v);
  };

  start().catch(e => { console.info('Odysseus : cartes postales (' + e.message + ')'); voyage = null; postcards(); });
})();
