/* Odysseus — le voyage : treize tableaux le long d'une même mer, une seule caméra, conduite par le défilement.
   Tout est fonction du temps T et de la position s dans le voyage : faire reculer T défait vraiment ce qui s'est passé. */
'use strict';

const TAU = Math.PI * 2, GAP = 240; /* distance entre deux tableaux */
const fract = x => x - Math.floor(x), SCENES_Z = k => -GAP * k;
const ease = x => { x = clamp(x); return x * x * x * (x * (x * 6 - 15) + 10); };
const angle = (a, b, t) => a + (fract((b - a) / TAU + .5) - .5) * TAU * t;
const chance = n => fract(Math.sin(n * 127.1 + 11.7) * 43758.5453);
const tint = (s, k = 1) => hex(s).map(x => x * k);

/* ---------- Les lumières : une par tableau */
const LIGHT = (() => {
  const base = {
    az: 0, el: 6, rad: .035, sun: tint('#ffd9a8', 3), halo: 1, zen: tint('#2f63b8'), stars: 0, mid: tint('#8fb4e6'), clouds: .5, hor: tint('#ffd2ac'), band: 6,
    amb: tint('#93a8cc'), lamp: 0, cut: 1, deep: tint('#0d4a70'), foam: .35, scat: tint('#2aa7a4'), chop: 1, fog: .0032, moon: 0, swell: 1, rain: 0, expo: 1, bloom: .8, vig: .5, beam: 0, storm: 0,
  };
  const make = o => ({ ...base, ...o });
  const night = make({
    az: 24, el: 26, rad: .02, sun: tint('#bcd0ff', .5), halo: .5, cut: .55, zen: tint('#071233'), stars: 1, mid: tint('#0f2453'), clouds: .28, hor: tint('#24477f'), band: 7,
    amb: tint('#33487c', .8), lamp: 1, deep: tint('#04132d'), foam: .1, scat: tint('#1b4d78', .6), chop: .8, fog: .0036, moon: 1, swell: .7, bloom: 1.05, vig: .7,
  });
  return {
    dawn: make({ az: -11.5, el: 3.1, rad: .029, sun: tint('#ffc98c', 6), halo: .45, zen: tint('#0b2f78'), mid: tint('#4a8ed2', .85), clouds: .5, hor: tint('#ff9f63', .7), band: 7.5, amb: tint('#9fbbe4', .95), lamp: .3, deep: tint('#063a63'), scat: tint('#1f9aa6', .9), swell: .85, bloom: .4, vig: .5 }),
    noon: make({ az: -130, el: 52, rad: .03, sun: tint('#fff1d8', 2.5), halo: .7, zen: tint('#1c62c4'), mid: tint('#6db2ee'), clouds: .5, hor: tint('#d3ebfb'), band: 7, amb: tint('#9dbbe2', .8), deep: tint('#025c92'), scat: tint('#2cc4bb', 1.1), foam: .16, fog: .0022, swell: .6, bloom: .35, vig: .35 }),
    sunset: make({ az: 0, el: 3.6, rad: .088, sun: tint('#ffab52', 2.6), halo: .75, zen: tint('#1d2566'), mid: tint('#7c4390'), clouds: .42, hor: tint('#ff8650', .92), band: 3.8, amb: tint('#8376b4', .95), deep: tint('#171f57'), scat: tint('#8c4470', .7), swell: .55, bloom: .55, vig: .6 }),
    dusk: make({ az: -30, el: -5, rad: 0, sun: tint('#ff9d7a', 1.2), halo: .8, zen: tint('#0f2056'), stars: .5, mid: tint('#3d529b'), clouds: .4, hor: tint('#e39690', .8), band: 5, amb: tint('#5f70ac', .9), lamp: .8, deep: tint('#0d1f47'), foam: .12, scat: tint('#355a92', .6), swell: .5, bloom: .7, vig: .6 }),
    beam: { ...night, beam: 1, moon: 1, az: -70, clouds: .4 },
    fleet: { ...night, fog: .0022, el: 60, stars: 1.25, clouds: .16, hor: tint('#2c5590') },
    moon: { ...night, az: 5, el: 11.5, rad: .15, sun: tint('#dfe6f5', 1), halo: .8, zen: tint('#0c1a45'), mid: tint('#1d3570'), hor: tint('#4a6ba6'), clouds: .42, stars: .8, amb: tint('#3d5288', .9), fog: .0042, swell: .5 },
    storm: make({
      az: 20, el: 12, rad: 0, sun: tint('#9fb4c4', .35), halo: .3, zen: tint('#141b28'), mid: tint('#2c3a48'), clouds: .86, hor: tint('#64787f'), band: 6, amb: tint('#5f7286', .7), lamp: .56,
      deep: tint('#0a222f'), foam: .9, scat: tint('#2c6d74', .9), chop: 1.25, fog: .0105, swell: 4.4, rain: 1, bloom: .7, vig: .8, storm: 1,
    }),
    after: { ...night, az: -13, el: 13.5, rad: .055, sun: tint('#dbe6ff', 1.25), halo: .8, zen: tint('#0a1b48'), mid: tint('#1c3b7c'), hor: tint('#5276b4'), clouds: .3, fog: .0034, swell: .6, amb: tint('#41588f', .95), stars: 1.1, lamp: .5 },
    theme: make({ az: 0, el: 1.6, rad: .07, sun: tint('#ffb062', 2.7), halo: .8, zen: tint('#1d3c88'), mid: tint('#6776c4'), hor: tint('#ff9f7a', .95), clouds: .4, band: 4.6, amb: tint('#7f8cc2', .95), lamp: .35, deep: tint('#122f5e'), scat: tint('#3d86a4', .8), swell: .45, bloom: .55 }),
    morning: make({ az: 32, el: 21, rad: .034, sun: tint('#ffe3b5', 3.1), zen: tint('#2767bd'), mid: tint('#86b8ee'), clouds: .62, hor: tint('#ffe2c8', .95), band: 5, amb: tint('#a3bce2'), deep: tint('#0c5480'), scat: tint('#33b4b2'), swell: .6, bloom: .6, vig: .4 }),
    open: make({ az: 60, el: 34, rad: .03, sun: tint('#ffeccc', 2.9), zen: tint('#1f5fb9'), mid: tint('#74b0ea'), clouds: .55, hor: tint('#d6e9f6'), band: 6, amb: tint('#a3c0e6'), deep: tint('#075a8a'), scat: tint('#2dbcb5'), swell: .7, bloom: .5, vig: .35 }),
    home: make({ az: 142, el: 24, rad: .04, sun: tint('#ffe0b4', 1.75), zen: tint('#1a5cba'), mid: tint('#74aeea'), clouds: .5, hor: tint('#dfeefa'), band: 5.5, amb: tint('#8fabda', .62), lamp: .1, deep: tint('#04628f'), scat: tint('#37c4b8', 1.1), foam: .22, fog: .0024, swell: .45, bloom: .4, vig: .4 }),
    stars: { ...night, el: -20, rad: 0, sun: tint('#8fb0ff', .2), stars: 1.5, clouds: .1, zen: tint('#050d28'), mid: tint('#0c1d47'), hor: tint('#2b4f8c'), fog: .003, swell: .4 },
  };
})();

const mixLight = (a, b, t) => {
  const o = {};
  for (const k in a) o[k] = typeof a[k] === 'number' ? lerp(a[k], b[k], t) : V.mix(a[k], b[k], t);
  return o;
};

/* ---------- Les tableaux : lumière, caméra (dans le repère du tableau), décalage du sujet pour laisser la place au texte (sx > 0 : vers la droite ; up : de combien il monte sur un écran
   en hauteur) ; by : écart de la caméra quand elle repart, pour contourner ce qui est devant elle (de combien, et quand) */
const SCENES = [
  { id: 'top', light: 'dawn', eye: [0, 6.6, 15], look: [0, 5.6, -30], fov: 39, sx: .33, up: .5, veil: [.5, 0, .1, 0] },
  { id: 'views', light: 'noon', eye: [0, 41, 25], look: [0, 0, -5], fov: 44, sx: .44, veil: [.62, 0, 0, 0] },
  { id: 'dual', light: 'sunset', eye: [0, 4.2, 27], look: [0, 6.6, -20], fov: 44, rise: .24, veil: [0, 0, .72, 0] },
  { id: 'rename', light: 'dusk', eye: [0, 3, 9.5], look: [0, 1.7, -10], fov: 38, sx: .34, veil: [.6, 0, 0, 0] },
  { id: 'search', light: 'beam', eye: [0, 7.5, 20], look: [0, 5.6, -30], fov: 42, sx: -.34, by: [7.5, .22], veil: [0, .62, 0, 0] },
  { id: 'speed', light: 'fleet', eye: [0, 24, 30], look: [0, 12, -120], fov: 52, rise: -.12, veil: [0, 0, 0, .35] },
  { id: 'archives', light: 'moon', eye: [0, 2.6, 19], look: [0, 6.2, -12], fov: 40, sx: .34, by: [-9.5, .12], veil: [.5, 0, 0, 0] },
  { id: 'safe', light: 'storm', eye: [0, 5.5, 17], look: [0, 3.4, -20], fov: 46, sx: -.36, by: [-5.5, .09], veil: [0, .72, 0, 0] },
  { id: 'theme', light: 'theme', eye: [0, 3, 14], look: [0, 4.6, -30], fov: 40, by: [5, .12], veil: [0, 0, .1, .42] },
  { id: 'far', light: 'morning', eye: [0, 4, 16], look: [0, 11.5, -26], fov: 48, sx: .34, veil: [.66, 0, 0, 0] },
  { id: 'tools', light: 'open', eye: [0, 10, 24], look: [0, 6, -40], fov: 46, veil: [0, 0, .2, .55] },
  { id: 'home', light: 'home', eye: [0, 11.6, 79], look: [0, 9.6, -14], fov: 36, sx: -.5, veil: [0, .66, 0, 0] },
  { id: 'family', light: 'stars', eye: [0, 6, 20], look: [0, 27, -40], fov: 56, veil: [.25, 0, .55, 0] },
];

/* La constellation du voilier : une étoile par application de la famille, Odysseus en tête de mât. */
const KIN = {
  at: [[0, 5.3], [1.75, 4.3], [2.75, 2.65], [3, .9], [-1.2, 3.75], [-2.05, 2.25], [-2.4, .8], [0, -.05], [-3.5, .05], [-2.35, -1.5], [0, -2.05], [2.35, -1.5], [3.6, .05]],
  links: [[0, 1], [1, 2], [2, 3], [0, 4], [4, 5], [5, 6], [0, 7], [3, 7], [6, 7], [8, 7], [7, 12], [8, 9], [9, 10], [10, 11], [11, 12]],
};

/* chemin lissé passant par des points [x, z] : place et cap */
function trail(pts, t, out) {
  const n = pts.length - 1, k = Math.min(Math.floor(t * n), n - 1), f = t * n - k;
  const p = i => pts[clamp(k + i, 0, n)], [a, b, c, d] = [p(-1), p(0), p(1), p(2)];
  const at = j => .5 * (2 * b[j] + (c[j] - a[j]) * f + (2 * a[j] - 5 * b[j] + 4 * c[j] - d[j]) * f * f + (3 * b[j] - a[j] - 3 * c[j] + d[j]) * f * f * f);
  const to = j => .5 * ((c[j] - a[j]) + 2 * (2 * a[j] - 5 * b[j] + 4 * c[j] - d[j]) * f + 3 * (3 * b[j] - a[j] - 3 * c[j] + d[j]) * f * f);
  out.x = at(0); out.z = at(1);
  out.h = Math.atan2(to(0), to(1));
  return out;
}

const WAY = {};
/* une feuille s'envole de a, tourne sur elle-même, se plie, et se pose en b ; f de 0 à 1 ; from : pli de départ */
function toss(o, b, f, a, z, high, flip = 1) {
  const k = 1 - f, up = Math.max(a[1], z[1]) + high, m1 = [a[0] * .8 + z[0] * .2, up * 1.12, a[2] * .85 + z[2] * .15], m2 = [a[0] * .15 + z[0] * .85, up * .92, a[2] * .2 + z[2] * .8];
  const g = j => a[j] * k * k * k + 3 * m1[j] * k * k * f + 3 * m2[j] * k * f * f + z[j] * f * f * f;
  o.x = g(0); o.y = g(1); o.z = g(2);
  const calm = smooth(1, .72, f), out = smooth(0, .16, f);
  o.fold = smooth(.93, .5, f);
  o.pitch = lerp(1.35, .7 * Math.sin(f * 11 * flip + b.r[2] * 9), out) * calm;
  o.roll = Math.sin(f * 9 + b.r[3] * 8) * .95 * calm * out;
  o.w = smooth(.94, 1, f);
  o.lamp = 0;
  return o;
}

/* ---------- La chorégraphie : où est chaque bateau, tableau par tableau. b : le bateau (rang, hasards) ; o : sa place. */

/* s'écarter en douceur d'un obstacle rond : rien ne saute quand un bateau s'en approche */
function clear(o, x, z, r) {
  const a = o.x - x, b = o.z - z, d = Math.hypot(a, b) + .001;
  if (d > r * 2) return;
  const k = (r + d * d / (4 * r)) / d;
  o.x = x + a * k; o.z = z + b * k;
}

const DANCE = [
  /* des feuilles sortent du dossier, se plient en vol, se posent, et prennent la mer vers l'horizon */
  (b, T, o) => {
    const way = [2, 1, 0, 1, 0, 0][b.i % 6], L = 92, A = .072, u = fract(T / L + b.u), v = Math.max((u - A) / (1 - A), 0);
    /* devant nous, sous le texte ; vers le soleil ; sur la droite */
    trail([[[2, -21], [7, -14], [0, -10], [-11, -4.5], [-27, -1], [-46, 2]], [[1, -20], [-6, -17], [-11, -29], [-14, -62], [-28, -132], [-46, -220]], [[3, -20], [9, -11], [14, -3], [24, 5], [42, 9]]][way], v, o);
    const wide = [7, 5 + v * v * 40, 7][way];
    o.x += (b.r[0] - .5) * wide; o.z += (b.r[1] - .5) * wide * .75;
    clear(o, -3.2, -5, 3.3);
    o.size = smooth(1, .95, v);
    if (u < A) toss(o, b, u / A, [3 + (b.r[4] - .5) * 12, 9.5, -36], [o.x, 0, o.z], 8 + b.r[5] * 5);
  },
  /* liste, grille ou colonnes : la flotte se range comme la vue choisie */
  (b, T, o, w) => {
    const n = w.small ? 72 : 120, i = b.i % n, wide = w.small ? 22 : 28, put = kind => {
      if (kind === 1) { const C = w.small ? 8 : 12, R = n / C; return [((i % C) / (C - 1) - .5) * wide, (Math.floor(i / C) / (R - 1) - .5) * 25, Math.PI]; }
      if (kind === 2) { const G = w.small ? 3 : 4, R = n / G / 2, g = Math.floor(i / (R * 2)), k = i % (R * 2); return [(g - (G - 1) / 2) * 8 + (k % 2 - .5) * 2.15, (Math.floor(k / 2) / (R - 1) - .5) * 25, Math.PI / 2]; }
      const R = w.small ? 8 : 8, C = n / R; return [((i % C) / (C - 1) - .5) * (w.small ? 19 : 30), (Math.floor(i / C) / (R - 1) - .5) * 24, Math.PI / 2];
    };
    const p = put(w.view.from), q = put(w.view.to), e = ease(w.view.p * 1.7 - b.r[0] * .7), go = Math.sin(e * Math.PI);
    o.x = lerp(p[0], q[0], e); o.z = lerp(p[1], q[1], e) - 3;
    o.h = angle(angle(p[2], q[2], e), Math.atan2(q[0] - p[0], q[1] - p[1]), go * .85);
    o.size = b.i < n ? .78 : 0;
  },
  /* deux dossiers, et les papiers qui volent de l'un à l'autre */
  (b, T, o, w) => {
    const n = Math.floor(w.count * .42);
    if (b.i < n) {
      const u = fract(T / 11 + b.i / n), s = (b.r[0] - .5) * 5, t = (b.r[1] - .5) * 5, k = Math.sin(u * Math.PI), out = smooth(0, .13, u) * smooth(1, .87, u);
      o.x = lerp(-9.6 + s, 9.6 + t, u);
      o.y = lerp(3.4, 7.6, smooth(0, .12, u) * smooth(1, .88, u)) + k * (6 + s * .9);
      o.z = lerp(-14.7 - s * .376, -14.7 + t * .376, u) + (b.r[2] - .5) * .7 + k * (b.r[3] - .35) * 9; /* dans la poche, parallèle au dossier */
      o.fold = 1; o.w = 0; o.size = 1.12;
      o.pitch = lerp(1.45, Math.sin(u * 15 + b.r[2] * 9) * .8, out);
      o.roll = Math.sin(u * 12 + b.r[4] * 9) * .9 * out;
      o.h = lerp(u < .5 ? .36 : -.36, Math.PI / 2 + Math.sin(u * 5 + b.r[5] * 6), out);
    } else {
      const u = fract(T / 130 + b.p[0]), z = 7 - Math.pow(b.p[1], .8) * 78;
      o.x = lerp(-46, 46, u) * (1 + Math.max(-z, 0) * .016); o.z = z < -6 && z > -20 ? z - 14 : z; o.h = Math.PI / 2 + (b.r[2] - .5) * .5;
    }
  },
  /* un rang de photos : demi-tour, et la coque porte son nouveau nom */
  (b, T, o) => {
    if (b.i < 12) {
      const t = fract(T / 17) * 17, k = b.i, turn = ease((t - 2 - k * .2) / 1.15) + ease((t - 11 - k * .12) / .95);
      o.x = -4.1 + k * 2.15 + (k % 2) * .7; o.z = 1.4 - k * 3.1; o.h = Math.PI / 2 + turn * Math.PI;
      o.name = k; o.doc = -1; o.size = 1.24 / b.size;
      o.roll = Math.sin(turn * TAU) * .16;
      o.lamp = 1;
    } else {
      const a = -.14 + b.p[0] * 1.25, d = 42 + b.p[1] * 125;
      o.x = Math.sin(a) * d; o.z = -Math.cos(a) * d; o.h = Math.PI + (b.r[2] - .5); o.lamp = 1;
    }
  },
  /* le phare cherche : ceux qui portent le mot s'allument */
  (b, T, o, w) => {
    const a = b.i * 2.39996 + .4, d = 9.5 + Math.pow(b.i / w.count, .72) * 62;
    o.x = Math.sin(a) * d * 1.15; o.z = -30 + Math.cos(a) * d * .82; o.h = a + 1.9 + Math.sin(T * .05 + b.r[0] * 9) * .4;
    if (o.x > 7 && o.z < 1) { if (b.i % 2) { o.size = 0; return; } o.x = 7 - (o.x - 7) * 1.1; } /* place au texte */
    if (o.z > 13) { o.z = 13 - (o.z - 13) * 2.4; o.x *= 1.5; }
    clear(o, -6.6, -6, 3.8);
    o.lamp = .55; o.size = 1.15;
    if (b.i % 5 === 2) { /* trouvé : le faisceau passe, il s'illumine puis s'apaise */
      const at = Math.atan2(o.x, o.z + 34), since = fract((w.beam(T) - at) / TAU) * TAU / w.beamRate;
      const hot = Math.exp(-since * .42) * smooth(0, .12, since);
      o.glow = hot * 1.5; o.tint = [.32, 1, .5]; o.hot = hot; o.name = 12; o.doc = -1;
    }
  },
  /* la grande flotte */
  (b, T, o, w) => {
    const z = -4 - Math.pow(b.i / w.count, 1.6) * 210;
    o.x = (b.u - .5) * (46 - z * 1.7); o.z = z; o.h = Math.PI + (b.r[1] - .5) * .7; o.lamp = 1; o.size = 1.25;
  },
  /* le ventre du cheval s'ouvre : ce qu'il cachait en sort */
  (b, T, o, w) => {
    const n = Math.floor(w.count * .17);
    if (b.i < n) {
      const u = fract(T / 40 + b.i / n), A = .16, side = (b.r[0] - .5) * 9, v = Math.max((u - A) / (1 - A), 0), f = u / A;
      trail([[-5.2, -3.4], [-12, 1], [-22, 3], [-42, 0]], v, o);
      o.x += (b.r[1] - .5) * 3; o.z += side * (.9 + v);
      if (f < 1) { toss(o, b, f, w.door, [o.x, 0, o.z], 3.2 + b.r[4] * 2, 1); o.size = .28 + .72 * smooth(.02, .3, f); }
      else { o.lamp = 1; o.size = smooth(1, .95, v); }
    } else {
      const a = (b.p[0] - .5) * Math.PI, d = 26 + b.p[1] * 90;
      o.x = Math.sin(a) * d * 1.3; o.z = -Math.cos(a) * d - 12; o.h = Math.PI + (b.r[2] - .5) * 1.2; o.lamp = 1;
    }
  },
  /* gros temps : personne ne coule */
  (b, T, o, w) => {
    const u = b.i / w.count;
    o.x = (b.u - .5) * (34 + u * 90); o.z = 6 - Math.pow(u, 1.2) * 74;
    if (o.x > 6 && o.z > -46) { if (b.i % 2) { o.size = 0; return; } o.x = 6 - (o.x - 6) * 1.7; } /* place au texte */
    clear(o, 1, -4, 4.4);
    o.x += Math.sin(T * .13 + b.r[2] * 9) * 1.1; o.z += Math.sin(T * .1 + b.r[3] * 9) * .9;
    o.h = 2.5 + (b.r[1] - .5) * .9; o.lamp = 1; o.size = 1.3;
    o.roll = Math.sin(T * 1.7 + b.r[4] * 9) * .16; o.pitch = Math.sin(T * 1.3 + b.r[5] * 9) * .1;
  },
  /* route au large, en éventail derrière le voilier */
  (b, T, o) => {
    const row = Math.floor(b.i / 2) + 1, s = b.i % 2 ? 1 : -1;
    o.x = s * (3 + row * 1.15) + (b.r[0] - .5) * 5; o.z = -28 - row * .55 + (b.r[1] - .5) * 12; o.h = Math.PI + Math.sin(T * .1 + b.r[2] * 6) * .12; o.lamp = 1;
  },
  /* à l'aube, les bateaux se déplient, deviennent avions, et montent vers les nuages */
  (b, T, o) => {
    const u = fract(T / 36 + b.u * 3.7), x = (b.p[0] - .5) * 42 + 6, z = 1 - b.p[1] * 46, t = u * 36;
    const up = smooth(9, 36, t), roll = Math.sin(t * .35 + b.r[2] * 6);
    o.x = x + roll * 5 * up; o.z = z - smooth(9.5, 36, t) * 96 - t * .16; o.y = smooth(7.2, 9.8, t) * 1.4 + Math.pow(up, 1.35) * (44 + b.r[3] * 26);
    o.fold = smooth(6.6, 8, t) + smooth(8, 9.6, t); o.w = smooth(7.6, 6.6, t);
    o.h = Math.PI + Math.sin(b.r[2] * 9) * .25 - roll * .3 * up; o.pitch = -smooth(8.4, 11, t) * .42 + .1 * up; o.roll = -Math.cos(t * .35 + b.r[2] * 6) * .42 * up;
    o.size = lerp(1.25, 1.5, up) * smooth(0, .8, t) * smooth(36, 34, t);
  },
  /* tous ensemble : la moitié en mer, l'autre en l'air */
  (b, T, o) => {
    const u = fract(T / 150 + b.p[0]), s = b.i % 2 ? 1 : -1, d = 14 + b.p[1] * 78;
    o.x = s * lerp(-1, 1, u) * (26 + d); o.z = 6 - d; o.h = s * Math.PI / 2;
    if (b.i % 3 === 0) { o.fold = 2; o.w = 0; o.y = 13 + b.r[2] * 20 + Math.sin(T * .4 + b.r[3] * 9) * 1.2; o.roll = Math.sin(T * .5 + b.r[3] * 9) * .22; o.pitch = -.06; o.size = 1.5; }
  },
  /* le retour : au port, les bateaux deviennent avions, montent en spirale autour de l'île et rentrent dans le dossier « Maison » */
  (b, T, o) => {
    const L = 78, A = .7, u = fract(T / L + b.u), v = Math.min(u / A, 1), wide = lerp(24, 6, v) * (b.r[0] - .5);
    trail([[-84, 52], [-42, 46], [-14, 30], [1.5, 10]], v, o);
    o.x += wide * .9; o.z += wide * .5 + (b.r[1] - .5) * 5 * (1 - v);
    clear(o, -7, 33, 3.6);
    if (u <= A) return;
    const f = (u - A) / (1 - A), g = Math.pow(f, .92), turn = g * TAU * 1.42, far = lerp(24, 3, Math.pow(g, 1.5)) + (b.r[0] - .5) * 5 * (1 - f), cz = lerp(-12, HOME_DOOR[2], g);
    const x = HOME_DOOR[0] + Math.sin(turn) * far, z = cz + Math.cos(turn) * far * .86, go = smooth(0, .07, f);
    o.x = lerp(o.x, x, go); o.z = lerp(o.z, z, go);
    o.y = smooth(.015, .06, f) * 1.5 + Math.pow(smooth(.02, .9, f), .85) * (HOME_DOOR[1] + 4 + b.r[2] * 3) - smooth(.9, 1, f) * 7;
    o.h = angle(o.h, turn + Math.PI / 2 + .12, go); o.w = smooth(.03, 0, f);
    o.fold = smooth(0, .04, f) + smooth(.04, .085, f) - smooth(.86, .95, f);
    o.roll = -.48 * go * smooth(1, .85, f); o.pitch = -.2 * go; o.size = 1.15 * smooth(1, .97, f);
  },
  /* la nuit revient, quelques lanternes au loin */
  (b, T, o) => { o.x = (b.p[0] - .42) * 210; o.z = -30 - b.p[1] * 130; o.h = Math.PI + b.r[2] * 2; o.lamp = 1; clear(o, 13, -28, 4.5); },
];

const HOME_DOOR = [2.9, 16.2, -24.5], DIVE = 11; /* l'ouverture du dossier « Maison » ; le tableau d'où l'on y plonge */

/* place et cap du voilier, tableau par tableau */
const FLAGSHIP = [
  T => [-3.2, -5, 3.7 + Math.sin(T * .11) * .06], () => [0, -44, Math.PI], T => [-26 + fract(T / 90) * 52, -34, Math.PI / 2], () => [3, -41, 2.2],
  () => [-6.6, -6, 2.25], () => [0, 4, Math.PI], () => [13, -30, -2.2], T => [1 + Math.sin(T * .2) * 1.2, -4, 2.3 + Math.sin(T * .33) * .12], () => [0, -15, Math.PI - .42],
  () => [9, -11, 2.6], T => [Math.sin(T * .03) * 14, -14, 2.1], () => [-7, 33, 2.6], () => [13, -28, 2.05],
];

/* la guirlande des fêtes, du 18 décembre au 6 janvier */
const BULBS = [[1.5, .07, .04], [1.1, .55, .07], [.05, 1, .2], [.09, .3, 1.6]];
const festive = d => (d.getMonth() === 11 && d.getDate() >= 18) || (d.getMonth() === 0 && d.getDate() <= 6);

/* ---------- Le moteur */
class Voyage {
  constructor(canvas, { small = false, still = false } = {}) {
    this.g = new Stage(canvas);
    this.canvas = canvas;
    this.small = small;
    this.still = still;
    this.T = 40; this.rate = 1; this.want = 1; this.s = 0; this.goal = 0; this.clock = 0;
    this.mouse = [0, 0]; this.lean = [0, 0];
    this.count = small ? 132 : 264;
    this.view = { from: 1, to: 1, p: 1 };
    this.theme = .5; this.themeAt = .5;
    this.lights = still ? 1.2 : 0; this.lightsOn = false;
    this.thrown = []; this.rings = [];
    this.door = [-.1, 4.9, -7.9]; /* la trappe du cheval, avant même qu'il soit là */
    this.intro = still ? 1 : 0;
    this.hearth = 0; this.dazzle = 0;
    this.words = new Float32Array(40).fill(9); this.pond = 0; /* où sont les textes : « calm » dans shaders.js ; hauteur de mer qu'ils couvrent en entier */
    this.dim = 0; this.dimAt = 0; this.calm = 0; this.calmAt = 0;
    this.beamRate = .62;
    this.feast = festive(new Date());
    this.beam = T => T * this.beamRate;
    this.scale = Math.min(window.devicePixelRatio || 1, small ? 1.6 : 1.75);
    const r = dice(77), papers = [[1, 1, 1], [1, 1, 1], [1, 1, 1], [1, 1, 1], tint('#fff4df'), tint('#dce8ff'), tint('#cfe0ff'), tint('#ffe6d8')];
    this.boats = Array.from({ length: this.count }, (_, i) => ({
      i, u: fract(i * .618034 + .13), p: [fract(i * .7548777 + r() * .05), fract(i * .5698403 + .5 + r() * .05)], r: Array.from({ length: 6 }, () => r()), doc: [0, 1, 2, 3, 0, 4, 5, 6, 0, 1][Math.floor(r() * 10)], tint: papers[Math.floor(r() * papers.length)], size: .88 + r() * .3,
      flip: r(),
    }));
    this.build();
  }

  build() {
    const g = this.g, gl = g.gl, r = dice(3);
    this.p = {};
    for (const k in SHADERS) this.p[k] = g.program(k, ...SHADERS[k]);

    /* tampons partagés : une image normale, son miroir, ses ombres */
    const size = FRAME.reduce((n, f) => n + f[1], 0);
    this.frame = new Float32Array(size);
    this.slot = {};
    let at = 0;
    for (const [n, s] of FRAME) { this.slot[n] = at; at += s; }
    this.ubo = [0, 1, 2].map(() => {
      const b = gl.createBuffer();
      gl.bindBuffer(gl.UNIFORM_BUFFER, b);
      gl.bufferData(gl.UNIFORM_BUFFER, size * 4, gl.DYNAMIC_DRAW);
      return b;
    });

    /* mer : secteur de disque, mailles fines près de la caméra */
    const [A, R] = this.small ? [180, 190] : [300, 300], grid = new Float32Array((A + 1) * (R + 1) * 2), ids = new Uint32Array(A * R * 6);
    for (let j = 0, k = 0; j <= R; j++) for (let i = 0; i <= A; i++) { grid[k++] = i / A * 2 - 1; grid[k++] = j / R; }
    for (let j = 0, k = 0; j < R; j++) for (let i = 0; i < A; i++) { const a = j * (A + 1) + i; ids.set([a, a + 1, a + A + 1, a + 1, a + A + 2, a + A + 1], k); k += 6; }
    this.sea = g.mesh(ids.length, [[g.buffer(grid), [[0, 2]]]], ids);
    this.seaFine = Math.log(7000) / R;

    /* papier */
    this.inst = new Float32Array((this.count + 60) * 16);
    this.instBuf = g.buffer(this.inst, gl.DYNAMIC_DRAW);
    this.paper = g.mesh(PAPER.length / 13, [[g.buffer(PAPER), [[0, 3], [1, 3], [2, 4], [3, 3]]], [this.instBuf, [[4, 4], [5, 4], [6, 4], [7, 4]], true]]);
    this.spark = new Float32Array((this.count + 140) * 8);
    this.sparkBuf = g.buffer(this.spark, gl.DYNAMIC_DRAW);
    this.sparks = g.mesh(1, [[this.sparkBuf, [[0, 4], [1, 4]]]], null, gl.POINTS);

    /* 100 500 lanternes : une par fichier du dossier d'essai */
    const N = this.fleetSize = 100500, many = new Float32Array(N * 4);
    for (let i = 0; i < N; i++) {
      const z = -14 - Math.pow(r(), .8) * 1500, x = (r() - .5) * (90 - z * 2.3);
      many.set([x, z, r(), clamp((-z / 1514) * .86 + r() * .1 + Math.abs(x) / 9000)], i * 4);
    }
    this.fleet = g.mesh(N, [[g.buffer(many), [[0, 4]]]], null, gl.POINTS);

    /* objets */
    const solid = c => { const d = c.data(); return g.mesh(d.length / 10, [[g.buffer(d), [[0, 3], [1, 3], [2, 4]]]]); };
    this.models = {
      back: solid(MODELS.folderBack()), front: solid(MODELS.folderFront('ship')), plain: solid(MODELS.folderFront('')), house: solid(MODELS.folderFront('home')),
      ship: solid(MODELS.ship()), tower: solid(MODELS.lighthouse()), horse: solid(MODELS.horse()), hatch: solid(MODELS.hatch()),
    };
    this.lazy = { island: () => solid(MODELS.island()) };

    /* étoiles, plus serrées le long de la voie lactée */
    const stars = [], axis = V.norm([.62, .5, .42]), e1 = V.norm(V.cross(axis, [0, 1, 0])), e2 = V.cross(axis, e1);
    for (let i = 0; i < 5200; i++) {
      const a = r() * TAU, y = r() * 1.02 - .02, milk = i % 2 === 0, w = (r() + r() + r() - 1.5) * .42;
      let d = [Math.sin(a) * Math.sqrt(1 - Math.min(y * y, 1)), y, Math.cos(a) * Math.sqrt(1 - Math.min(y * y, 1))];
      if (milk) d = V.norm(V.add(V.add(V.mul(e1, Math.cos(a)), V.mul(e2, Math.sin(a))), V.mul(axis, w)));
      if (d[1] < 0) continue;
      const m = Math.pow(r(), 10);
      stars.push(...d, (milk ? 1.15 : 1.4) + m * 5, (milk ? .1 : .2) + r() * .42 + m * 2.4, r());
    }
    this.stars = g.mesh(stars.length / 6, [[g.buffer(new Float32Array(stars)), [[0, 3], [1, 3]]]], null, gl.POINTS);

    /* faisceau, pluie, traits */
    this.shaft = g.mesh(12, [[g.buffer(new Float32Array([0, -1, 0, 1, -1, 0, 1, 1, 0, 0, -1, 0, 1, 1, 0, 0, 1, 0, 0, -1, 1, 1, -1, 1, 1, 1, 1, 0, -1, 1, 1, 1, 1, 0, 1, 1])), [[0, 3]]]]);
    const drops = [];
    for (let i = 0; i < (this.small ? 1600 : 3600); i++) { const p = [r(), r(), r()]; drops.push(...p, 0, ...p, 1); }
    this.rain = g.mesh(drops.length / 4, [[g.buffer(new Float32Array(drops)), [[0, 4]]]], null, gl.LINES);
    this.boltBuf = g.buffer(new Float32Array(4 * 6 * 64), gl.DYNAMIC_DRAW);
    this.bolt = g.mesh(0, [[this.boltBuf, [[0, 4]]]]);
    this.kinBuf = g.buffer(new Float32Array(KIN.at.length * 6), gl.DYNAMIC_DRAW);
    this.kin = g.mesh(KIN.at.length, [[this.kinBuf, [[0, 3], [1, 3]]]], null, gl.POINTS);
    this.netBuf = g.buffer(new Float32Array(KIN.links.length * 24), gl.DYNAMIC_DRAW);
    this.net = g.mesh(KIN.links.length * 6, [[this.netBuf, [[0, 4]]]]);
    this.pick = -1;
  }

  async load() {
    const g = this.g, gl = g.gl;
    try { await Promise.race([document.fonts.load('650 60px Commissioner'), new Promise(r => setTimeout(r, 1200))]); } catch (e) { /* police du système */ }
    const paint = c => g.texture(c.width, c.height, { data: c, mips: true });
    this.docs = paint(printDocs());
    this.names = paint(printNames());
    await g.ready();
    const bake = (name, size) => {
      const t = g.target(size, size, { format: gl.RGBA8 });
      const tex = g.texture(size, size, { format: gl.RGBA8, mips: true, repeat: true });
      gl.bindFramebuffer(gl.FRAMEBUFFER, t.fbo);
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, tex, 0);
      gl.viewport(0, 0, size, size);
      gl.disable(gl.DEPTH_TEST); gl.disable(gl.BLEND);
      g.use(this.p[name]);
      g.full();
      gl.bindTexture(gl.TEXTURE_2D, tex);
      gl.generateMipmap(gl.TEXTURE_2D);
      return tex;
    };
    this.water = bake('water', 512);
    this.noise = bake('noise', 1024);
    this.shadeMap = g.target(1024, 1024, { format: gl.RGBA8 });
    this.resize();
  }

  resize() {
    const c = this.canvas, g = this.g, gl = g.gl, W = c.clientWidth, H = c.clientHeight, fine = Math.min(this.scale, Math.sqrt(3.4e6 / (W * H + 1))); /* 3,4 millions de points au plus */
    const w = Math.max(2, Math.round(W * fine)), h = Math.max(2, Math.round(H * fine));
    if (this.main && this.main.w === w && this.main.h === h) return;
    c.width = w; c.height = h;
    [this.main, this.flat, this.mirror, ...(this.blur || []), ...(this.grow || [])].forEach(t => g.free(t));
    const samples = Math.min(gl.getInternalformatParameter(gl.RENDERBUFFER, gl.RGB10_A2, gl.SAMPLES)[0] || 0, 4);
    this.main = g.target(w, h, { samples, depth: true });
    this.flat = g.target(w, h, { mips: true });
    const k = this.small ? .5 : .6;
    this.mirror = g.target(Math.round(w * k), Math.round(h * k), { depth: true });
    this.blur = []; this.grow = [];
    for (let i = 1; i <= 6; i++) {
      const s = [Math.max(2, w >> i), Math.max(2, h >> i)];
      this.blur.push(g.target(...s));
      if (i < 6) this.grow.push(g.target(...s));
    }
  }

  /* ---------- houle, côté processeur : pour poser un objet sur l'eau */
  waves(L) {
    const f = this.frame, w = this.slot.W, q = this.slot.Q;
    const set = [[74, 12, .95], [47, -18, .85], [31, 35, .8], [19.5, -42, .8], [12.4, 8, .75], [7.7, 58, .7], [4.6, -30, .6], [2.9, 22, .5]];
    set.forEach(([len, deg, steep], i) => {
      const a = (deg + 205) * Math.PI / 180, k = TAU / len;
      let high = len * .0072 * (i < 2 ? .75 : 1);
      high *= lerp(1, L.swell, i < 4 ? 1 : .35);
      f.set([Math.sin(a), Math.cos(a), k, high], w + i * 4);
      f.set([fract((-Math.sqrt(9.81 * k) * this.T * .82 + i * 1.7) / TAU) * TAU, steep, len, 0], q + i * 4);
    });
  }

  swell(x, z) {
    const f = this.frame, w = this.slot.W, q = this.slot.Q, d = [0, 0, 0], n = [0, 1, 0];
    for (let i = 0; i < 6; i++) {
      const W = f.subarray(w + i * 4, w + i * 4 + 4), Q = f.subarray(q + i * 4, q + i * 4 + 4);
      const t = W[2] * (W[0] * x + W[1] * z) + Q[0], s = Math.sin(t), c = Math.cos(t);
      d[0] += W[0] * Q[1] * W[3] * c; d[1] += W[3] * s; d[2] += W[1] * Q[1] * W[3] * c;
      n[0] -= W[0] * W[2] * W[3] * c; n[1] -= Q[1] * W[2] * W[3] * s; n[2] -= W[1] * W[2] * W[3] * c;
    }
    return [d, V.norm(n)];
  }

  /* posé sur l'eau : matrice (place, cap, assiette) */
  afloat(x, z, h, size, sink = 0, soft = 1) {
    const [d, n0] = this.swell(x, z), n = V.norm(V.mix([0, 1, 0], n0, soft)), f0 = [Math.sin(h), 0, Math.cos(h)], r = V.norm(V.cross(n, f0)), f = V.cross(r, n);
    return [...r.map(v => v * size), 0, ...n.map(v => v * size), 0, ...f.map(v => v * size), 0, x + d[0], d[1] * soft + sink, z + d[2], 1];
  }

  /* ---------- une image */
  aim() {
    const s = clamp(this.s, 0, SCENES.length - 1), k = Math.min(Math.floor(s), SCENES.length - 2), f = s - k, e = ease(f), a = SCENES[k], b = SCENES[k + 1];
    const w = this.canvas.clientWidth, h = this.canvas.clientHeight, aspect = w / h, tall = clamp((1.15 - aspect) / .55), snug = clamp((1.6 - aspect) / .45) * (1 - tall); /* écran debout ; écran presque carré */
    const oa = -GAP * k, ob = -GAP * (k + 1);
    const pose = (c, o) => {
      const back = 1 + tall * .55 + snug * .24, eye = V.add(V.mul(V.sub(c.eye, c.look), back), c.look);
      return [[eye[0], Math.max(eye[1], 1.4), eye[2] + o], [c.look[0], c.look[1], c.look[2] + o]];
    };
    const [ea, la] = pose(a, oa), [eb, lb] = pose(b, ob), arch = Math.sin(Math.PI * e);
    let eye = V.mix(ea, eb, e), look = V.mix(la, lb, e);
    const near0 = (1 - ease(this.intro)) * smooth(.5, .1, s);
    if (near0 > 0) { eye = V.mix(eye, [10, 2.2, -1], near0); look = V.mix(look, [2, 9, -37], near0); }
    eye[1] += arch * 5; look[1] -= arch * 1.5;
    if (a.by) { const [x, at] = a.by, go = smooth(0, at * .8, e) * smooth(at * 2.5, at * 1.25, e); eye[0] += x * go; look[0] += x * .6 * go; }
    this.hearth = 0; /* la lumière du dossier « Maison », jusqu'à l'éblouissement */
    if (k === DIVE && f > 0) { /* on monte au-dessus de l'île, on plonge dans le dossier « Maison », et l'on ressort sous les étoiles */
      const p = smooth(0, .5, f), q = 1 - p, r = smooth(.5, 1, f), in0 = HOME_DOOR;
      const path = (s, c, d, z) => [0, 1, 2].map(i => s[i] * q * q * q + 3 * c[i] * q * q * p + 3 * d[i] * q * p * p + z[i] * p * p * p);
      if (f < .5) {
        eye = V.add(path(a.eye, [0, 19, 42], [in0[0], 40, -14], [in0[0], 13.6, in0[2]]), [0, 0, oa]);
        look = V.add(V.mix(a.look, [in0[0], 15.5 - 13 * smooth(.84, 1, p), in0[2] - .5], smooth(0, .5, p)), [0, 0, oa]);
      } else {
        eye = V.add(V.mix([0, 2.6, 34], b.eye, r), [0, 0, ob]);
        look = V.add(V.mix([0, 3, -40], b.look, r), [0, 0, ob]);
      }
      this.hearth = f < .5 ? smooth(.27, .46, f) + 4 * smooth(.4, .495, f) : 5 * Math.exp((.5 - f) * 17) * smooth(.88, .6, f);
    }
    this.inside = Math.max(this.hearth, this.dazzle); /* les yeux mettent un instant à se refaire à la nuit */
    const t = this.clock, sway = this.still ? 0 : 1, L = this.L;
    eye[0] += (this.lean[0] * 1.5 + Math.sin(t * .13) * .35) * sway; eye[1] += (this.lean[1] * .7 + Math.sin(t * .17 + 1) * .16) * sway;
    if (L.storm > 0) { const [d] = this.swell(eye[0], eye[2]); eye[1] += d[1] * .55 * L.storm; look[1] += d[1] * .25 * L.storm; }
    eye[1] = Math.max(eye[1], 1.1);
    const up = V.norm([Math.sin(t * .4) * .018 * L.storm - this.lean[0] * .006, 1, 0]);
    const m = k === DIVE ? smooth(0, .32, f) : e, fov = lerp(a.fov, b.fov, m) * (1 + tall * .34) * Math.PI / 180;
    const sx = lerp(a.sx || 0, b.sx || 0, m) * (1 - tall) * clamp((aspect - .7) / .75), sy = lerp(a.rise || 0, b.rise || 0, e) + tall * lerp(a.up ?? .9 * Math.abs(a.sx || 0), b.up ?? .9 * Math.abs(b.sx || 0), m);
    const far = 5200, near = .28, view = M.look(eye, look, up), proj = M.persp(fov, aspect, near, far, sx, sy);
    /* ombre derrière le texte : du côté où il est, en bas sur un écran en hauteur */
    const v = [0, 1, 2, 3].map(i => lerp(a.veil[i], b.veil[i], m));
    v[3] += .12 * smooth(.5, 1, this.theme) * this.here(8);
    this.veil = [v[0] * (1 - tall), v[1] * (1 - tall), Math.max(v[2], Math.max(v[0], v[1]) * 1.15 * tall), v[3]];
    this.tall = tall; this.eye = eye; this.VP = M.mul(proj, view); this.IVP = M.inv(this.VP); this.proj = proj; this.viewM = view;
    this.pixel = 2 * Math.tan(fov / 2) / this.main.h;
    /* secteur de mer à dessiner */
    const fwd = V.norm(V.sub(look, eye)), az = Math.atan2(fwd[0], fwd[2]);
    let open = .3;
    for (const [x, y] of [[-1, -1], [1, -1], [-1, 1], [1, 1], [-1, 0], [1, 0], [0, -1]]) {
      const p = M.apply(this.IVP, [x, y, -1]), q = M.apply(this.IVP, [x, y, 1]), d = V.norm(V.sub(q.slice(0, 3).map(v => v / q[3]), p.slice(0, 3).map(v => v / p[3])));
      if (d[1] < -.86) open = Math.PI;
      else open = Math.max(open, Math.abs((fract((Math.atan2(d[0], d[2]) - az) / TAU + .5) - .5) * TAU));
    }
    this.fan = [Math.sin(az), Math.cos(az), Math.min(open * 1.06 + .04, Math.PI), this.seaFine];
  }

  lightNow() {
    const s = clamp(this.s, 0, SCENES.length - 1), k = Math.min(Math.floor(s), SCENES.length - 2), f = s - k;
    const of = i => {
      const c = SCENES[i];
      if (c.id === 'theme') return this.themeLight();
      if (c.id === 'safe') return mixLight(LIGHT.storm, LIGHT.after, ease(this.calm));
      return LIGHT[c.light];
    };
    return mixLight(of(k), of(k + 1), k === DIVE ? (f < .5 ? smooth(.1, .5, f) * .3 : 1) : smooth(.12, .88, f));
  }

  /* la poignée du thème lève ou couche le soleil */
  themeLight() {
    const v = this.theme, a = LIGHT.theme, dark = { ...LIGHT.stars, az: 0, stars: 1, lamp: 1, rad: .05 }, light = { ...LIGHT.open, az: 0, el: 20, rad: .045, clouds: .55, sun: tint('#ffe9c4', 3) };
    const o = v < .5 ? mixLight(dark, a, smooth(0, .5, v)) : mixLight(a, light, smooth(.5, 1, v));
    o.el = v < .5 ? lerp(-9, 6, v * 2) : lerp(6, 14.5, v * 2 - 1); o.az = 24 * smooth(.5, 1, v); /* il monte, et s'écarte du titre */
    return o;
  }

  flash(T) { /* éclairs : [force, numéro] */
    let best = [0, 0];
    for (let i = 0; i < 2; i++) {
      const c = Math.floor(T / 3.1) - i, at = c * 3.1 + chance(c) * 2.2, d = T - at;
      if (chance(c + .5) < .42 || d < 0 || d > 1.2) continue;
      const v = Math.exp(-d * 11) + .7 * Math.exp(-Math.abs(d - .17) * 26);
      if (v > best[0]) best = [v, c];
    }
    return best;
  }

  /* recopie l'état dans le bloc partagé */
  share(i, VP, IVP, eye, w, h, mirror) {
    const f = this.frame, s = this.slot, L = this.L, gl = this.g.gl, el = L.el * Math.PI / 180, az = L.az * Math.PI / 180;
    const sun = this.sun = [Math.sin(az) * Math.cos(el), Math.sin(el), -Math.cos(az) * Math.cos(el)];
    f.set(VP, s.VP); f.set(IVP, s.IVP);
    f.set([...eye, this.T % 3600], s.cam);
    f.set([...sun, L.rad], s.sun); f.set([...L.sun, L.halo], s.sunC); f.set([...L.zen, L.stars], s.zen); f.set([...L.mid, L.clouds], s.mid); f.set([...L.hor, L.band], s.hor);
    f.set([...L.amb, L.lamp], s.amb); f.set([...L.deep, L.foam], s.deep); f.set([...L.scat, L.chop], s.scat);
    f.set([this.flag[0], this.flag[1], this.flag[2], this.flag[3] * (1 - this.here(1))], s.ship);
    f.set([0, SCENES_Z(4) - 34, this.beam(this.T), L.beam * this.here(4)], s.beam);
    f.set([L.fog, this.pixel, this.bang[0] * L.storm, mirror], s.misc);
    f.set([w, h, L.moon, L.rain], s.view);
    gl.bindBuffer(gl.UNIFORM_BUFFER, this.ubo[i]);
    gl.bufferSubData(gl.UNIFORM_BUFFER, 0, f);
  }

  here(k) { return smooth(.62, .3, Math.abs(this.s - k)); }

  /* place de chaque bateau : entre la danse d'un tableau et celle du suivant */
  sail() {
    const s = clamp(this.s, 0, SCENES.length - 1), k = Math.min(Math.floor(s), SCENES.length - 2), f = s - k, T = this.T, out = this.inst, glow = this.spark, L = this.L;
    let n = 0, m = 0;
    const put = o => {
      if (o.size <= .01) return;
      out.set([o.x, o.z, o.h, o.size, o.y - .02, o.fold, o.lamp, o.doc, o.tint[0], o.tint[1], o.tint[2], o.glow, o.pitch, o.roll, o.w, o.name], n++ * 16);
      const lit = o.lamp * L.lamp * (1 - Math.min(o.fold, 1));
      if (lit > .03) glow.set([o.x, o.y + .5 * o.size, o.z, 2.5 * o.size * (.75 + lit * .25), .72 * lit, .33 * lit, .1 * lit, o.w], m++ * 8);
      if (o.hot > .02) glow.set([o.x, o.y + .8, o.z, 7, .16 * o.hot, 1.3 * o.hot, .42 * o.hot, 1], m++ * 8);
    };
    const place = (b, i) => {
      const o = { x: 0, z: 0, h: 0, size: 1, y: 0, fold: 0, lamp: 0, glow: 0, hot: 0, pitch: 0, roll: 0, w: 1, doc: b.doc, name: -1, tint: b.tint };
      DANCE[i](b, T, o, this);
      o.size *= b.size;
      o.z += SCENES_Z(i);
      return o;
    };
    for (const b of this.boats) {
      const e = k === DIVE ? +(f >= .5) : ease(f * 1.35 - b.r[5] * .35);
      if (e <= 0) { put(place(b, k)); continue; }
      if (e >= 1) { put(place(b, k + 1)); continue; }
      const p = place(b, k), q = place(b, k + 1), o = e < .5 ? { ...p } : { ...q }, go = Math.sin(e * Math.PI);
      for (const v of ['x', 'z', 'size', 'y', 'fold', 'lamp', 'glow', 'hot', 'pitch', 'roll', 'w']) o[v] = lerp(p[v], q[v], e);
      o.tint = V.mix(p.tint, q.tint, e);
      o.h = angle(angle(p.h, q.h, e), Math.PI, go * .9);
      put(o);
    }
    /* lancés d'un clic sur l'eau */
    for (const c of this.thrown) {
      const o = { ...c, size: 1.35, lamp: 1, glow: 0, hot: 0, pitch: 0, roll: 0, w: 1, y: 0, fold: 0, name: -1 };
      const far = Math.max(this.clock - c.at, 0) * .5;
      o.x = c.x + Math.sin(c.h) * far * c.p; o.z = c.z + Math.cos(c.h) * far * c.p;
      if (c.p < 1) toss(o, c, Math.max(c.p, .001), [c.x + 5, 15, c.z + 6], [o.x, 0, o.z], 2, 1);
      if (c.p < .04) o.size *= c.p / .04;
      put(o);
    }
    if (this.here(6) > .01) { /* étiquette collée sur le flanc du cheval */
      const m = M.mul(this.horseAt, M.move(-1.13, 4.42, -1.05)), d = M.dir(this.horseAt, [-1, 0, 0]);
      out.set([m[12], m[14], Math.atan2(d[0], d[2]), .92, m[13] - .06, 1, 0, 7, 1, 1, 1, .12, Math.PI / 2, 0, 0, -1], n++ * 16);
    }
    return [n, m];
  }

  /* objets pleins, avec leur matrice */
  props() {
    const list = [], T = this.T, H = k => this.here(k), Z = SCENES_Z, add = (mesh, m, wind, tone) => list.push([mesh, m, wind || [0, 0, 0, 0], tone || [0, 0, 0, 0]]);
    const folder = (x, z, h, size, open, front, k, glow = 1) => {
      const up = H(k), [d] = this.swell(x, z), base = M.chain(M.move(x, d[1] * .5 - size * .07 - (1 - up) * size * 1.05, z), M.turn([0, 1, 0], h), M.turn([0, 0, 1], Math.sin(T * .31 + x) * .008), M.scale(size));
      add(this.models.back, M.mul(base, M.turn([1, 0, 0], -.11)));
      add(front, M.chain(base, M.move(0, 0, .045), M.turn([1, 0, 0], open)));
      const p = M.apply(base, [0, .5, .1]);
      this.lamps.push([p[0], p[1], p[2], size * .95, .9 * glow, .5 * glow, .2 * glow]);
      return base;
    };
    this.lamps = [];
    if (H(0) > .01) folder(3, Z(0) - 37, -.2, 18, .44 + Math.sin(T * .5) * .015, this.models.front, 0, .8);
    if (H(2) > .01) { folder(-9.6, Z(2) - 15.5, .36, 10.6, .5, this.models.plain, 2, .7); folder(9.6, Z(2) - 15.5, -.36, 10.6, .5, this.models.plain, 2, .7); }
    if (H(4) > .01) {
      add(this.models.tower, M.chain(M.move(0, -(1 - H(4)) * 16, Z(4) - 34), M.scale(1.12)));
      this.lamps.push([0, 12.9 - (1 - H(4)) * 16, Z(4) - 34, 13, 2.2, 1.6, .85]);
    }
    if (H(6) > .01) {
      const base = M.mul(this.afloat(0, Z(6) - 9.5, .95, 1.12, -(1 - H(6)) * 13, .3), M.id());
      this.horseAt = base;
      add(this.models.horse, base);
      const open = -(.12 + 2.1 * (0.5 - .5 * Math.cos(clamp(H(6)) * Math.PI)));
      add(this.models.hatch, M.chain(base, M.move(-1.0, 3.72, .72), M.turn([0, 0, 1], -open), M.scale(-1, 1, 1)));
      const p = M.apply(base, [-1.2, 4.4, .72]);
      this.door = [p[0], p[1], p[2] - Z(6)];
      this.lamps.push([p[0], p[1], p[2], 5.5, 2.4, 1.35, .5], [p[0], p[1], p[2], 1.8, 2, 1.25, .5]);
    }
    if (this.s > 10.3 && this.s < 11.5) {
      if (!this.models.island) this.models.island = this.lazy.island();
      const up = smooth(10.3, 10.65, this.s), y = -(1 - up) * 26;
      add(this.models.island, M.chain(M.move(0, y, Z(11) - 14), M.scale(.72)));
      const base = M.chain(M.move(2.9, 11.25 + y, Z(11) - 25.2), M.turn([0, 1, 0], -.12), M.scale(7.8));
      add(this.models.back, M.mul(base, M.turn([1, 0, 0], -.1)));
      add(this.models.house, M.chain(base, M.move(0, 0, .045), M.turn([1, 0, 0], .42)));
      this.lamps.push([2.9, 15.5 + y, Z(11) - 24.1, 7.5, .9, .5, .2]);
      add(this.models.tower, M.chain(M.move(10, y - .3, Z(11) + 9), M.scale(.58)));
    }
    /* le voilier */
    const [x, z, h] = this.flag, gust = .55 + .16 * Math.sin(T * .7) + this.L.storm * .25;
    const ship = this.afloat(x, z, h, 1.12, .04, .75);
    add(this.models.ship, ship, [gust, .05 + this.L.storm * .08, 0, 0]);
    if (this.feast) for (let i = 0; i < 19; i++) { /* pendant les fêtes, une guirlande de la proue à la poupe, par le haut du mât */
      const f = i <= 9 ? i / 9 : (i - 9) / 9, [a, b] = i <= 9 ? [[2, 2.95], [5.35, 0]] : [[5.35, 0], [2.5, -2.7]];
      const p = M.apply(ship, [0, lerp(a[0], b[0], f) - Math.sin(f * Math.PI) * .5, lerp(a[1], b[1], f)]), on = (.6 + .4 * Math.sin(T * 1.7 + i * 2.4)) * lerp(.2, 1, this.L.lamp);
      this.lamps.push([p[0], p[1], p[2], .95, ...BULBS[i % 4].map(v => v * on)]);
    }
    return list;
  }

  place() {
    const s = clamp(this.s, 0, SCENES.length - 1), k = Math.min(Math.floor(s), SCENES.length - 2), e = k === DIVE ? +(s - k >= .5) : ease(s - k), a = FLAGSHIP[k](this.T), b = FLAGSHIP[k + 1](this.T), go = Math.sin(e * Math.PI);
    this.flag = [lerp(a[0], b[0], e), lerp(a[1] + SCENES_Z(k), b[1] + SCENES_Z(k + 1), e), angle(angle(a[2], b[2], e), Math.PI, go * .9), .55 + go * .6];
  }

  objects(list, boats, lamps, pass) {
    const g = this.g, gl = g.gl;
    if (pass !== 2) gl.enable(gl.DEPTH_TEST);
    const p = this.p.solid;
    g.use(p, {});
    for (const [mesh, m, wind, tone] of list) {
      gl.uniformMatrix4fv(p.at.uModel, false, m);
      gl.uniform4fv(p.at.uWind, wind);
      gl.uniform4fv(p.at.uTone, tone);
      g.draw(mesh);
    }
    g.use(this.p.paper, { tDocs: this.docs, tNames: this.names });
    if (boats) g.draw(this.paper, boats);
    if (pass === 2) return;
    gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE); gl.depthMask(false);
    if (lamps) { g.use(this.p.glow, {}); g.draw(this.sparks, 0, lamps); }
    gl.disable(gl.BLEND); gl.depthMask(true);
  }

  draw() {
    const g = this.g, gl = g.gl, p = this.p;
    const L = this.L = this.lightNow();
    this.bang = this.flash(this.T);
    this.waves(L);
    this.place();
    this.aim();
    const f = this.frame, rip = this.slot.rip;
    for (let i = 0; i < 4; i++) { const r = this.rings[i], age = r ? this.clock - r[2] : 9; f.set(r && age >= 0 && age < 5 ? [r[0], r[1], age, r[3] * (1 - age / 5)] : [0, 0, 0, 0], rip + i * 4); }
    const list = this.props(), [boats, sparks0] = this.sail();
    let sparks = sparks0;
    for (const q of this.lamps) this.spark.set([...q, 0], sparks++ * 8);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.instBuf); gl.bufferSubData(gl.ARRAY_BUFFER, 0, this.inst, 0, boats * 16);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.sparkBuf); gl.bufferSubData(gl.ARRAY_BUFFER, 0, this.spark, 0, sparks * 8);

    const eye = this.eye, W = this.main.w, H = this.main.h, bind = i => gl.bindBufferBase(gl.UNIFORM_BUFFER, 0, this.ubo[i]);
    this.share(0, this.VP, this.IVP, eye, W, H, 0);
    const under = M.mul(this.VP, M.scale(1, -1, 1));
    this.share(1, under, this.IVP, [eye[0], -eye[1], eye[2]], this.mirror.w, this.mirror.h, 1);
    /* ombres portées sur l'eau, quand le soleil est assez haut */
    const dark = smooth(.12, .3, this.sun[1]) * (1 - L.moon) * (1 - L.storm), R = 46, look = V.mix(eye, [0, 0, 0], 0);
    const fz = -this.viewM[10], fx = -this.viewM[2], reach = Math.min(Math.abs(eye[1] / Math.max(this.viewM[6], .16)), 34), cx = look[0] + fx * reach, cz = look[2] + fz * reach;
    const kx = this.sun[0] / Math.max(this.sun[1], .1), kz = this.sun[2] / Math.max(this.sun[1], .1);
    const shade = [1 / R, 0, 0, 0, -kx / R, -kz / R, -.005, 0, 0, 1 / R, 0, 0, -cx / R, -cz / R, 0, 1];
    if (dark > 0) {
      this.share(2, shade, this.IVP, eye, 1024, 1024, 1);
      bind(2);
      g.into(this.shadeMap);
      gl.disable(gl.DEPTH_TEST); gl.disable(gl.BLEND);
      gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT);
      this.objects(list, boats, 0, 2);
    }
    /* image miroir */
    bind(1);
    g.into(this.mirror);
    gl.clearColor(0, 0, 0, 0); gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    gl.disable(gl.BLEND);
    this.objects(list, boats, sparks, 1);
    /* image */
    bind(0);
    g.into(this.main);
    gl.clear(gl.COLOR_BUFFER_BIT | gl.DEPTH_BUFFER_BIT);
    gl.disable(gl.DEPTH_TEST); gl.disable(gl.BLEND);
    g.use(p.sky, { tNoise: this.noise }); g.full();
    gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE);
    if (L.stars > .02) { g.use(p.stars, {}); g.draw(this.stars); }
    this.strike(L);
    this.family(L);
    gl.disable(gl.BLEND);
    gl.enable(gl.DEPTH_TEST); gl.depthMask(true);
    const pond = Math.round(this.pond * H); /* jusqu'à cette hauteur, un texte couvre toute la largeur : la mer calme suffit */
    gl.enable(gl.SCISSOR_TEST);
    for (const [name, low, high] of [['pond', 0, pond], ['sea', pond, H]]) if (high > low) {
      gl.scissor(0, low, W, high - low);
      g.use(p[name], { tWater: this.water, tNoise: this.noise, tMirror: this.mirror.tex, tShade: this.shadeMap.tex }, { uFan: this.fan, uShade: shade, uDark: [dark, 0, 0, 0], uText: this.words });
      g.draw(this.sea);
    }
    gl.disable(gl.SCISSOR_TEST);
    this.objects(list, boats, sparks, 0);
    gl.enable(gl.BLEND); gl.blendFunc(gl.ONE, gl.ONE); gl.depthMask(false);
    const five = this.here(5);
    if (this.lights > 0 && five > .01) { g.use(p.fleet, {}, { uFleet: [0, SCENES_Z(5), this.lights, .8 * five] }); g.draw(this.fleet); }
    if (L.beam * this.here(4) > .02) {
      const a = this.beam(this.T), from = [0, 12.9, SCENES_Z(4) - 34];
      for (const [turn, k] of [[0, 1], [Math.PI, .8]]) {
        g.use(p.shaft, { tNoise: this.noise }, { uFrom: [...from, .07], uTo: [Math.sin(a + turn), -.055, Math.cos(a + turn), 190], uTone: [1, .84, .55, .34 * k * L.beam * this.here(4)] });
        g.draw(this.shaft);
      }
    }
    if (L.rain > .02) { gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA); g.use(p.rain, {}, { uRain: [this.T * 27, 7, 3, L.rain * .8] }); g.draw(this.rain); }
    gl.depthMask(true); gl.disable(gl.BLEND); gl.disable(gl.DEPTH_TEST);

    /* halo, étalonnage */
    gl.bindFramebuffer(gl.READ_FRAMEBUFFER, this.main.fbo); gl.bindFramebuffer(gl.DRAW_FRAMEBUFFER, this.flat.fbo);
    gl.blitFramebuffer(0, 0, W, H, 0, 0, W, H, gl.COLOR_BUFFER_BIT, gl.NEAREST);
    const levels = n => { gl.bindTexture(gl.TEXTURE_2D, this.flat.tex); gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAX_LEVEL, n); };
    levels(0);
    let src = this.flat;
    this.blur.forEach((t, i) => { g.into(t); g.use(p.down, { tSrc: src.tex }, { uStep: [1 / src.w, 1 / src.h, i ? 0 : L.cut, 0] }); g.full(); src = t; });
    for (let i = this.grow.length - 1; i >= 0; i--) { const t = this.grow[i]; g.into(t); g.use(p.up, { tSrc: src.tex, tAdd: this.blur[i].tex }, { uStep: [1 / src.w, 1 / src.h, .92, 0] }); g.full(); src = t; }
    levels(1000); gl.generateMipmap(gl.TEXTURE_2D); /* les images réduites dont le flou se sert */
    this.halo = src;
    this.finish();
  }

  /* la dernière touche : couleurs, flou, ombre sous les textes. La seule à refaire quand le tableau est immobile et que la page défile */
  finish() {
    const g = this.g, L = this.L;
    g.into(null);
    g.use(this.p.final, { tSrc: this.flat.tex, tGlow: this.halo.tex, tHaze: this.grow[2].tex, tNoise: this.noise }, { uLook: [L.expo, L.bloom * .16, L.vig, this.tall > .5 ? .13 : .17], uVeil: this.veil, uInside: [this.inside, this.tall * .3, this.small ? 10 : 18, 0], uText: this.words, uDim: [...V.mix(L.deep, [.004, .012, .035], .62).map(v => v * .55), this.dim * .78] });
    g.full();
  }

  /* direction d'une étoile de la famille ; sa place à l'écran */
  kinDir(i) {
    const wide = this.canvas.clientWidth / this.canvas.clientHeight, unit = clamp(wide * 4.6, 2.9, 4.9) * Math.PI / 180, [x, y] = KIN.at[i], az = (x + 1 - (this.tall || 0)) * unit, el = .41 + .2 * (this.tall || 0) + (y - 1.8) * unit;
    return [Math.sin(az) * Math.cos(el), Math.sin(el), -Math.cos(az) * Math.cos(el)];
  }

  kinAt(i) {
    const p = M.apply(this.VP, V.add(this.eye, V.mul(this.kinDir(i), 900)));
    return [(p[0] / p[3] * .5 + .5) * this.canvas.clientWidth, (.5 - p[1] / p[3] * .5) * this.canvas.clientHeight];
  }

  family(L) {
    const near = smooth(.55, .1, Math.abs(this.s - 12));
    if (near < .01) return;
    const g = this.g, gl = g.gl, dirs = KIN.at.map((_, i) => this.kinDir(i)), px = this.pixel * 900 * .85, net = [];
    const data = dirs.flatMap((d, i) => [...d, (i ? 9 : 15) * (i === this.pick ? 1.6 : 1), (i ? 2.4 : 4.4) * near * (i === this.pick ? 1.7 : 1), i ? .15 + .5 * chance(i) : .55]);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.kinBuf); gl.bufferSubData(gl.ARRAY_BUFFER, 0, new Float32Array(data));
    g.use(this.p.stars, {}); g.draw(this.kin);
    KIN.links.forEach(([a, b], i) => {
      const f = smooth(0, 1, near * 2.6 - i / KIN.links.length * 1.6), p = V.add(this.eye, V.mul(dirs[a], 900)), q = V.mix(p, V.add(this.eye, V.mul(dirs[b], 900)), f);
      const along = V.norm(V.sub(q, p)), s = V.mul(V.norm(V.cross(along, dirs[a])), px), glow = .5 + .5 * +(a === this.pick || b === this.pick);
      const c = [V.sub(p, s), V.add(p, s), V.add(q, s), V.sub(q, s)];
      for (const k of [0, 1, 2, 0, 2, 3]) net.push(...c[k], f > .01 ? glow : 0);
    });
    gl.bindBuffer(gl.ARRAY_BUFFER, this.netBuf); gl.bufferSubData(gl.ARRAY_BUFFER, 0, new Float32Array(net));
    g.use(this.p.line, {}, { uTone: [.55, .74, 1, .55 * near] });
    g.draw(this.net);
  }

  /* éclair ramifié, au loin */
  strike(L) {
    const [v, seed] = this.bang;
    if (v * L.storm < .05) return;
    const g = this.g, gl = g.gl, r = dice(seed * 31 + 5), pts = [], right = [this.viewM[0], this.viewM[4], this.viewM[8]];
    const fwd = [-this.viewM[2], 0, -this.viewM[10]], base = V.add(this.eye, V.add(V.mul(V.norm(fwd), 330), V.mul(right, (r() - .5) * 420)));
    const run = (p, end, wide, force, deep) => {
      while (p[1] > end && pts.length < 60 * 24) {
        const q = [p[0] + (r() - .5) * 26, p[1] - 9 - r() * 13, p[2]], s = V.mul(right, wide);
        const a = V.sub(p, s), b = V.add(p, s), c = V.add(q, s), d = V.sub(q, s);
        for (const x of [a, b, c, a, c, d]) pts.push(...x, force);
        if (deep && r() < .3) run(q, q[1] - 30 - r() * 40, wide * .5, force * .45, 0);
        p = q;
      }
    };
    run([base[0], 175, base[2]], 0, .75, 1, 1);
    const data = new Float32Array(pts);
    gl.bindBuffer(gl.ARRAY_BUFFER, this.boltBuf); gl.bufferData(gl.ARRAY_BUFFER, data, gl.DYNAMIC_DRAW);
    g.use(this.p.line, {}, { uTone: [.75, .85, 1, 7 * Math.min(v, 1) * L.storm] });
    g.draw(this.bolt, 0, data.length / 4);
  }

  /* ---------- le temps qui passe */
  step(dt) {
    if (!this.still) this.clock += dt;
    this.intro = Math.min(1, this.intro + dt / 4.5);
    this.rate += (this.want - this.rate) * (1 - Math.exp(-dt * 4));
    if (!this.still) this.T += dt * this.rate;
    this.s += (this.goal - this.s) * (1 - Math.exp(-dt * 5.5));
    if (Math.abs(this.goal - this.s) < 1e-4 || this.still) this.s = this.goal;
    for (let i = 0; i < 2; i++) this.lean[i] += (this.mouse[i] - this.lean[i]) * (1 - Math.exp(-dt * 2.2));
    const v = this.view;
    if (v.p < 1) v.p = this.still ? 1 : Math.min(1, v.p + dt / 2.6);
    this.dazzle = Math.max(this.hearth, this.dazzle * Math.exp(-dt * 4.2));
    this.dim += (this.dimAt - this.dim) * (1 - Math.exp(-dt * 6));
    this.calm += clamp(this.calmAt - this.calm, -dt / 2.2, dt / 2.6);
    this.theme += (this.themeAt - this.theme) * (1 - Math.exp(-dt * 7));
    if (this.lightsOn) this.lights = this.still ? 1.2 : Math.min(1.2, this.lights + dt);
    else this.lights = Math.max(0, this.lights - dt * 3);
    for (const c of this.thrown) {
      const was = c.p;
      c.p = c.back ? Math.max(0, c.p - dt / .9) : Math.min(1, c.p + dt / 1.7);
      if (was < 1 && c.p === 1) this.ring(c.x, c.z, .16);
    }
    this.thrown = this.thrown.filter(c => !(c.back && c.p <= 0));
  }

  /* le temps recule quelques secondes, puis reprend */
  rewind(s = 1.5) {
    this.want = -7;
    clearTimeout(this.later);
    this.later = setTimeout(() => { this.want = 1; }, s * 1000);
  }

  arrange(kind) {
    const v = this.view;
    if (v.to === kind) return;
    this.view = { from: v.p > .5 ? v.to : v.from, to: kind, p: 0 };
  }

  ring(x, z, force) { this.rings.unshift([x, z, this.clock, force]); this.rings.length = Math.min(this.rings.length, 4); }

  /* un clic sur l'eau : un rond, et un bateau de plus ; coordonnées de la fenêtre */
  touch(px, py) {
    const x = px / this.canvas.clientWidth * 2 - 1, y = 1 - py / this.canvas.clientHeight * 2;
    const a = M.apply(this.IVP, [x, y, -1]), b = M.apply(this.IVP, [x, y, 1]), p = a.slice(0, 3).map(v => v / a[3]), d = V.norm(V.sub(b.slice(0, 3).map(v => v / b[3]), p));
    if (d[1] > -.012) return false;
    const t = -this.eye[1] / d[1], at = V.add(this.eye, V.mul(d, t));
    if (t > 150) return false;
    const r = () => Math.random();
    if (this.thrown.length > 40) this.thrown.shift();
    this.thrown.push({ x: at[0], z: at[2], h: Math.atan2(d[0], d[2]) + (r() - .5) * .8, p: 0, at: this.clock + 1.7, r: [r(), r(), r(), r(), r(), r()], doc: Math.floor(r() * 7), tint: [1, 1, 1] });
    return true;
  }

  recall() {
    const c = [...this.thrown].reverse().find(q => !q.back);
    if (c) c.back = true;
    return !!c;
  }
}

