/* Odysseus — tout ce qu'on voit flotter, fabriqué ici : papier plié, dossier de l'icône, voilier, phare, cheval, île.
   Repère d'un objet : x à droite, y en haut, z vers l'avant. */
'use strict';

/* ---------- La feuille : trois formes pour les mêmes plis (bateau, feuille à plat, avion).
   Les triangles couvrent toute la feuille et se tiennent par leurs sommets : elle se plie sans jamais se déchirer. */
const PAPER = (() => {
  /* sommet : place dans la feuille, bateau, avion, lueur de la lanterne ; x du côté droit, le gauche est son miroir */
  const at = {
    O: [[.5, .5], [0, 1.22, 0], [0, -.2, -.25], .3],
    F: [[.5, 1], [0, .76, 1.36], [0, 0, 1.32], .12],
    B: [[.5, 0], [0, .76, -1.36], [0, .06, -1.05], .12],
    P: [[.5, .73], [0, .3, .62], [0, -.09, .5], .95],
    Q: [[.5, .27], [0, .3, -.62], [0, -.32, -1.03], .95],
    m: [[.7, .5], [.25, .36, 0], [.014, .05, -.1], 1],
    r: [[.87, .5], [.5, .43, 0], [.86, .17, -1.05], .55],
    f: [[1, 1], [.03, -.08, .76], [.2, .062, .1], .25],
    k: [[1, .5], [.13, -.12, 0], [.36, .094, -.5], .4],
    b: [[1, 0], [.03, -.08, -.76], [.2, .1, -1.0], .25],
  };
  const faces = ['OPm', 'OmQ', 'PFm', 'Frm', 'mrB', 'mBQ', 'Ffr', 'rfk', 'rkb', 'rbB'], out = [];
  for (const side of [1, -1]) for (const [n, f] of faces.entries()) {
    [...f].forEach((v, i) => {
      const [leaf, boat, plane, glow] = at[v];
      out.push(boat[0] * side, boat[1], boat[2], plane[0] * side, plane[1], plane[2],
        .5 + (leaf[0] - .5) * side, leaf[1], glow, n > 5 ? side : 0, +(i === 0), +(i === 1), +(i === 2));
    });
  }
  return new Float32Array(out);
})();

/* ---------- Pâte à modeler : des triangles, chacun avec sa couleur.
   « own » : lumière propre (0 à 1), ou toile qui prend le vent (-1 - gonflement). */
class Clay {
  constructor() { this.out = []; this.m = M.id(); this.own = 0; }

  at(m, draw) {
    const old = this.m;
    this.m = M.mul(old, m);
    draw(this);
    this.m = old;
    return this;
  }

  tri(a, b, c, col, own = this.own) {
    const q = [a, b, c], p = q.map(v => M.apply(this.m, v));
    const n = V.norm(V.cross(V.sub(p[1], p[0]), V.sub(p[2], p[0])));
    for (let i = 0; i < 3; i++) {
      const k = typeof col === 'function' ? col(q[i]) : col;
      this.out.push(p[i][0], p[i][1], p[i][2], n[0], n[1], n[2], k[0], k[1], k[2], typeof own === 'number' ? own : own[i]);
    }
  }

  quad(a, b, c, d, col, own = this.own) {
    const o = typeof own === 'number' ? [own, own, own, own] : own;
    this.tri(a, b, c, col, [o[0], o[1], o[2]]);
    this.tri(a, c, d, col, [o[0], o[2], o[3]]);
  }

  /* peau tendue d'un anneau de points au suivant */
  loft(rings, col, caps = true, own = this.own) {
    for (let i = 0; i + 1 < rings.length; i++) {
      const a = rings[i], b = rings[i + 1], c = Array.isArray(col[0]) ? col[i] : col;
      for (let j = 0; j < a.length; j++) { const k = (j + 1) % a.length; this.quad(a[j], a[k], b[k], b[j], c, own); }
    }
    if (!caps) return;
    for (const [r, c] of [[rings[0], col[0]], [rings[rings.length - 1], col[col.length - 1]]])
      for (let j = 1; j + 1 < r.length; j++) this.tri(r[0], r[j], r[j + 1], Array.isArray(col[0]) ? c : col, own);
  }

  /* membre plié : section à huit pans le long d'une ligne [y, z] ; tailles [demi-largeur, demi-épaisseur] */
  limb(path, sizes, x, col) {
    const rings = path.map(([y, z], i) => {
      const a = path[Math.max(i - 1, 0)], b = path[Math.min(i + 1, path.length - 1)], l = Math.hypot(b[0] - a[0], b[1] - a[1]);
      const ny = (b[1] - a[1]) / l, nz = -(b[0] - a[0]) / l, [w, h] = sizes[i];
      return [[.55, 1], [1, .42], [1, -.42], [.55, -1], [-.55, -1], [-1, -.42], [-1, .42], [-.55, 1]]
        .map(([u, v]) => [x + u * w, y + v * h * ny, z + v * h * nz]);
    });
    this.loft(rings, col);
  }

  /* révolution autour de y : profil [rayon, hauteur], une couleur par étage */
  lathe(profile, sides, cols, own = []) {
    for (let i = 0; i + 1 < profile.length; i++) for (let j = 0; j < sides; j++) {
      const p = [[i, j], [i, j + 1], [i + 1, j + 1], [i + 1, j]].map(([k, s]) => {
        const a = s / sides * Math.PI * 2;
        return [Math.sin(a) * profile[k][0], profile[k][1], Math.cos(a) * profile[k][0]];
      });
      this.quad(...p, cols[i % cols.length], own[i] || this.own);
    }
  }

  box(x, y, z, w, h, d, col, own = this.own) {
    const p = (i, j, k) => [x + (i - .5) * w, y + j * h, z + (k - .5) * d];
    this.quad(p(0, 0, 1), p(1, 0, 1), p(1, 1, 1), p(0, 1, 1), col, own);
    this.quad(p(1, 0, 0), p(0, 0, 0), p(0, 1, 0), p(1, 1, 0), col, own);
    this.quad(p(1, 0, 1), p(1, 0, 0), p(1, 1, 0), p(1, 1, 1), col, own);
    this.quad(p(0, 0, 0), p(0, 0, 1), p(0, 1, 1), p(0, 1, 0), col, own);
    this.quad(p(0, 1, 1), p(1, 1, 1), p(1, 1, 0), p(0, 1, 0), col, own);
  }

  /* plaque découpée dans un contour [x, y] (sens direct), arêtes adoucies ; couleur constante ou selon la hauteur */
  slab(shape, thick, col, bevel = 0) {
    const n = shape.length, h = thick / 2;
    const inner = !bevel ? shape : shape.map((p, i) => {
      const a = shape[(i + n - 1) % n], b = shape[(i + 1) % n], l = Math.hypot(b[0] - a[0], b[1] - a[1]) || 1;
      return [p[0] - (b[1] - a[1]) / l * bevel, p[1] + (b[0] - a[0]) / l * bevel];
    });
    for (const [a, b, c] of ears(inner)) {
      this.tri([...inner[a], h], [...inner[b], h], [...inner[c], h], col);
      this.tri([...inner[a], -h], [...inner[c], -h], [...inner[b], -h], col);
    }
    const rings = bevel ? [[inner, h], [shape, h - bevel], [shape, bevel - h], [inner, -h]] : [[shape, h], [shape, -h]];
    for (let k = 0; k + 1 < rings.length; k++) for (let i = 0; i < n; i++) {
      const j = (i + 1) % n, [p, zp] = rings[k], [q, zq] = rings[k + 1];
      this.quad([...p[i], zp], [...q[i], zq], [...q[j], zq], [...p[j], zp], col);
    }
  }

  data() { return new Float32Array(this.out); }
}

/* triangles d'un contour simple, même creux */
function ears(p) {
  const ids = p.map((_, i) => i), out = [], area = (a, b, c) => (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
  for (let guard = 0; ids.length > 3 && guard < 2000; guard++) {
    const n = ids.length;
    const i = ids.findIndex((b, k) => {
      const a = ids[(k + n - 1) % n], c = ids[(k + 1) % n];
      if (area(p[a], p[b], p[c]) <= 1e-9) return false;
      return !ids.some(q => q !== a && q !== b && q !== c && area(p[a], p[b], p[q]) >= 0 && area(p[b], p[c], p[q]) >= 0 && area(p[c], p[a], p[q]) >= 0);
    });
    const k = i < 0 ? 0 : i;
    out.push([ids[(k + n - 1) % n], ids[k], ids[(k + 1) % n]]);
    ids.splice(k, 1);
  }
  out.push(ids);
  return out;
}

/* contour aux coins arrondis : sommets [x, y, rayon] */
function rounded(points, steps = 7) {
  const out = [], n = points.length;
  points.forEach(([x, y, r], i) => {
    if (!r) { out.push([x, y]); return; }
    const a = points[(i + n - 1) % n], b = points[(i + 1) % n];
    const u = V.norm([a[0] - x, a[1] - y, 0]), v = V.norm([b[0] - x, b[1] - y, 0]);
    for (let s = 0; s <= steps; s++) {
      const t = s / steps, k = 1 - t;
      out.push([x + u[0] * r * k * k + v[0] * r * t * t, y + u[1] * r * k * k + v[1] * r * t * t]);
    }
  });
  return out;
}

/* courbe de Bézier du dessin de l'icône, en points */
const curve = (a, b, c, d, n = 10) => Array.from({ length: n + 1 }, (_, i) => {
  const t = i / n, k = 1 - t;
  return [0, 1].map(j => a[j] * k * k * k + 3 * b[j] * k * k * t + 3 * c[j] * k * t * t + d[j] * t * t * t);
});

const fade = (low, high, top) => p => V.mix(low, high, clamp(p[1] / top));

const MODELS = {
  /* Le dossier de l'icône (même dessin, 1,16 de large) : dos avec son onglet, rabat, emblème. */
  folderBack() {
    const c = new Clay();
    c.slab(rounded([[-.58, 0, .08], [.58, 0, .08], [.58, .78, .08], [-.06, .78, .03], [-.16, .88, .03], [-.58, .88, .08]]), .03, fade(hex('#24519f'), hex('#4a7fd6'), .88), .008);
    return c;
  },

  folderFront(emblem) {
    const c = new Clay(), white = hex('#ffffff'), q = ([x, y]) => [(x - 64) / 100, (110 - y) / 100];
    c.slab(rounded([[-.58, 0, .08], [.58, 0, .08], [.58, .7, .08], [-.58, .7, .08]]), .03, fade(hex('#4383dd'), hex('#7fb2f5'), .7), .008);
    c.own = .32;
    if (emblem === 'ship') c.at(M.move(0, 0, .021), () => {
      c.slab([[65.6, 52], [65.6, 82], ...curve([86, 82], [86, 70], [80, 58], [66, 52])].map(q).reverse(), .008, white);
      c.slab([[62.4, 58], [62.4, 82], [49, 82], ...curve([49, 82], [49, 71], [53, 63], [62, 58]).slice(1)].map(q), .008, hex('#eef4fc'));
      c.slab([[62.5, 48.5], [65.5, 48.5], [65.5, 87], [62.5, 87]].map(q).reverse(), .012, hex('#ffc53d'));
      c.own = 0;
      c.slab([[42, 88], ...curve([42, 88], [44, 96], [52, 100], [64, 100], 6), ...curve([64, 100], [76, 100], [84, 96], [86, 88], 6)].map(q), .012, hex('#2a3f66'));
      c.own = .32;
      const wave = [];
      for (let x = 30; x <= 96; x += 2) wave.push([x, 104 - 2.3 * Math.sin((x - 30) / 11 * Math.PI)]);
      c.slab([...wave.map(p => [p[0], p[1] + 1.5]), ...wave.reverse().map(p => [p[0], p[1] - 1.5])].map(q), .006, hex('#d6e6fb'));
    });
    if (emblem === 'home') c.at(M.move(0, 0, .021), () => {
      c.slab([[-.21, .32], [-.15, .32], [-.15, .13], [-.05, .13], [-.05, .27], [.05, .27], [.05, .13], [.15, .13], [.15, .32], [.21, .32], [0, .53]], .01, white);
    });
    return c;
  },

  /* Le voilier de l'icône : coque marine, mât d'or, voiles blanches ; l'œil peint à la proue, comme en Grèce. */
  ship() {
    const c = new Clay(), navy = hex('#2c4a80'), dark = hex('#1b2f57'), gold = hex('#ffb733'), white = hex('#fdfdfb'), wood = hex('#c99a5b');
    const N = 14, side = [0, .16, .5, .84, 1], L = 2.7;
    const width = t => .86 * Math.pow(Math.max(1 - Math.pow(Math.abs(t), 2.3), 0), .7), top = t => .52 + (t > 0 ? .78 : .62) * Math.pow(Math.abs(t), 2.6);
    const keel = t => -.5 + .72 * Math.pow(Math.abs(t), 3.2);
    /* point de la coque : t le long (-1 poupe, 1 proue), h du plat-bord (0) à la quille (1) */
    const skin = (t, h, s) => [s * width(t) * Math.pow(Math.cos(h * Math.PI / 2), .72), lerp(top(t), keel(t), Math.pow(h, .82)), t * L];
    for (const s of [1, -1]) for (let i = 0; i < N; i++) for (let j = 0; j + 1 < side.length; j++) {
      const a = i / N * 2 - 1, b = (i + 1) / N * 2 - 1, col = j === 0 ? gold : j === 1 ? navy : dark;
      c.quad(skin(a, side[j], s), skin(b, side[j], s), skin(b, side[j + 1], s), skin(a, side[j + 1], s), col);
    }
    for (let i = 0; i < N; i++) {
      const a = i / N * 2 - 1, b = (i + 1) / N * 2 - 1, y = -.14;
      c.quad([-width(a) * .95, top(a) + y, a * L], [width(a) * .95, top(a) + y, a * L], [width(b) * .95, top(b) + y, b * L], [-width(b) * .95, top(b) + y, b * L], wood);
    }
    /* étrave, et poupe qui se recourbe vers l'avant */
    c.own = .22;
    const horn = (pts, w) => c.limb(pts, pts.map((_, i) => [w * (1 - i / pts.length * .6), w * 1.3 * (1 - i / pts.length * .6)]), 0, gold);
    horn([[.95, 2.55], [1.4, 2.78], [1.95, 2.9]], .075);
    horn([[.85, -2.5], [1.45, -2.82], [2.05, -2.86], [2.5, -2.6], [2.62, -2.2], [2.42, -1.95]], .08);
    c.own = .1;
    /* œil */
    for (const s of [1, -1]) {
      const eye = (r, k, out, col, hx = 1.55) => {
        const mid = skin(.7, .3, s), ring = [];
        for (let i = 0; i < 12; i++) {
          const a = i / 12 * Math.PI * 2, p = skin(.7 + Math.cos(a) * r * hx / L, .3 - Math.sin(a) * r * k, s);
          ring.push([p[0] + s * out, p[1], p[2]]);
        }
        ring.forEach((p, i) => c.tri([mid[0] + s * out, mid[1], mid[2]], p, ring[(i + 1) % 12], col));
      };
      eye(.24, .62, .022, white);
      eye(.115, 1.1, .034, hex('#3f82e0'), 1);
      eye(.055, 1.1, .044, dark, 1);
    }
    /* mât, bôme, voiles, flamme */
    c.own = .22;
    c.lathe([[.075, .3], [.06, 3], [.045, 5.35], [0, 5.42]], 7, [gold]);
    c.at(M.chain(M.move(0, 1.12, -.05), M.turn([1, 0, 0], -Math.PI / 2 - .05)), () => c.lathe([[.045, 0], [.035, 2.45], [0, 2.47]], 6, [gold]));
    const sail = (edge, y0, y1, z0, sign) => {
      const R = 9, C = 6, p = (i, j) => { const h = i / R, w = edge(h); return [0, lerp(y0, y1, h), z0 + sign * w * j / C]; };
      const k = (i, j) => -1 - Math.sin(Math.min(1, j / C) * Math.PI * .94) * Math.sin(clamp(i / R * .92 + .08) * Math.PI);
      for (let i = 0; i < R; i++) for (let j = 0; j < C; j++)
        c.quad(p(i, j), p(i, j + 1), p(i + 1, j + 1), p(i + 1, j), white, [k(i, j), k(i, j + 1), k(i + 1, j + 1), k(i + 1, j)]);
    };
    sail(h => 2.3 * Math.pow(1 - h, .62) + .02, 1.22, 5.1, -.1, -1);
    sail(h => 1.95 * Math.pow(1 - h, .85) + .02, .98, 4.3, .16, 1);
    c.own = 0;
    for (let i = 0; i < 6; i++) {
      const y = 5.3, a = i / 6, b = (i + 1) / 6, w = t => .17 * (1 - t), o = t => -1 - t * .5;
      c.quad([0, y - w(a), -a * 1.25], [0, y - w(b), -b * 1.25], [0, y + w(b), -b * 1.25], [0, y + w(a), -a * 1.25], hex('#4a8df0'), [o(a), o(b), o(b), o(a)]);
    }
    return c;
  },

  /* Le phare : papier roulé, bandes bleues, sur son rocher. */
  lighthouse() {
    const c = new Clay(), white = hex('#f6f7f9'), blue = hex('#3f7fdc'), navy = hex('#223a66'), prof = [], cols = [];
    for (let i = 0; i <= 8; i++) prof.push([1.55 - i * .072, 2 + i * 1.05]);
    for (let i = 0; i < 8; i++) cols.push(i % 2 ? blue : white);
    c.lathe(prof, 16, cols);
    c.lathe([[.95, 10.4], [1.5, 10.6], [1.5, 10.85], [.8, 10.85]], 16, [navy]);
    c.lathe([[.78, 10.85], [.78, 12.1]], 10, [hex('#ffdf9a')], [1]);
    c.lathe([[1.12, 12.1], [.98, 12.35], [.1, 13.4], [0, 13.9]], 16, [blue]);
    const r = dice(5), rock = [hex('#5b6b84'), hex('#6d7d95'), hex('#4b5a74')];
    MODELS.boulder(c, r, 0, 0, 5.2, 2.7, rock);
    MODELS.boulder(c, r, 4.6, 1.4, 2.6, 1.3, rock);
    MODELS.boulder(c, r, -4.2, 2, 2.1, .9, rock);
    return c;
  },

  boulder(c, r, x, z, radius, high, cols) {
    const R = 5, S = 11, jig = Array.from({ length: (R + 1) * S }, () => .78 + r() * .44);
    const p = (i, j) => {
      const k = i / R, a = (j % S) / S * Math.PI * 2 + i * .21, w = radius * (1.15 - .95 * Math.pow(1 - k, 1.7)) * jig[i * S + j % S];
      return i ? [x + Math.sin(a) * w, -1.6 + (high + 1.6) * (1 - Math.pow(k, 1.6)) * (.86 + .14 * jig[i * S + j % S]), z + Math.cos(a) * w] : [x, high, z];
    };
    for (let i = 0; i < R; i++) for (let j = 0; j < S; j++) {
      const col = cols[Math.floor(r() * cols.length)];
      c.tri(p(i, j), p(i + 1, j), p(i + 1, j + 1), col);
      if (i) c.tri(p(i, j), p(i + 1, j + 1), p(i, j + 1), col);
    }
  },

  /* Le cheval de Troie, en carton d'emballage ; la trappe est à part. */
  horse() {
    const c = new Clay(), kraft = hex('#c9955a'), light = hex('#dcae74'), dark = hex('#8a5c33'), edge = hex('#6b4527');
    c.limb([[4.75, -2.75], [4.72, -1.8], [4.42, -.3], [4.55, 1.2], [4.9, 2.25]], [[.55, .7], [1.02, 1.2], [1.0, 1.12], [.96, 1.25], [.55, .8]], 0, kraft);
    c.limb([[4.95, 1.55], [6.1, 2.45], [7.25, 2.95], [7.95, 3.0]], [[.66, 1.12], [.5, .86], [.38, .6], [.3, .42]], 0, light);
    c.limb([[8.0, 2.72], [7.86, 3.3], [7.2, 4.15], [6.72, 4.7], [6.5, 4.92]], [[.32, .42], [.42, .56], [.3, .4], [.27, .33], [.2, .22]], 0, kraft);
    for (const s of [1, -1]) {
      c.limb([[8.2, 2.86], [8.62, 2.8], [9.0, 2.92]], [[.12, .16], [.1, .13], [.01, .02]], s * .24, light);
      c.limb([[4.3, 1.55], [2.95, 1.78], [1.95, 1.62], [1.35, 1.7]], [[.42, .62], [.3, .42], [.2, .26], [.22, .28]], s * .66, kraft);
      c.limb([[4.5, -1.95], [3.25, -1.62], [2.2, -2.42], [1.35, -2.25]], [[.46, .86], [.36, .56], [.21, .3], [.22, .28]], s * .7, kraft);
      c.box(s * .66, .95, 1.78, .54, .46, .74, dark);
      c.box(s * .7, .95, -2.16, .54, .46, .74, dark);
      /* œil et naseau */
      c.box(s * .4, 7.72, 3.42, .08, .16, .24, edge);
      c.box(s * .23, 6.68, 4.72, .06, .09, .12, edge);
    }
    /* crinière plissée, queue */
    const crest = [[8.35, 2.62], [7.9, 2.3], [7.3, 2.08], [6.65, 1.72], [6.0, 1.22], [5.5, .62]];
    for (let i = 0; i + 1 < crest.length; i++) {
      const [y0, z0] = crest[i], [y1, z1] = crest[i + 1], out = [(y0 + y1) / 2 + .42, (z0 + z1) / 2 - .62];
      for (const s of [1, -1]) c.quad([s * .13, y0 - .18, z0 + .28], [0, out[0], out[1]], [0, out[0] - .2, out[1] - .02], [s * .13, y1 - .18, z1 + .3], s > 0 ? dark : edge);
    }
    c.limb([[5.35, -2.85], [5.3, -3.5], [4.4, -3.95], [3.2, -3.8], [2.4, -3.95]], [[.16, .2], [.22, .3], [.26, .36], [.2, .3], [.03, .05]], 0, dark);
    /* plate-forme à roues, radeau */
    c.box(0, .55, -.2, 3.1, .4, 7.2, dark);
    for (const s of [1, -1]) for (const z of [-2.7, 2.3])
      c.at(M.chain(M.move(s * 1.62, .52, z), M.turn([0, 0, 1], Math.PI / 2)), () => { c.lathe([[0, -.16], [.62, -.16], [.62, .16], [0, .16]], 14, [edge]); c.lathe([[0, .18], [.2, .17], [.2, -.17], [0, -.18]], 8, [light]); });
    for (let i = 0; i < 9; i++) c.at(M.move(-3.2 + i * .8, -.2, -.2), () => c.at(M.turn([1, 0, 0], Math.PI / 2), () =>
      c.lathe([[0, -5.1 - (i % 3) * .16], [.4, -5.05 - (i % 3) * .16], [.4, 5 + (i % 2) * .2], [0, 5.05 + (i % 2) * .2]], 9, [i % 2 ? hex('#a7794a') : hex('#9a6c40')])));
    return c;
  },

  hatch() { /* fermée : contre le flanc droit ; s'ouvre vers le bas autour de son bord inférieur */
    const c = new Clay();
    c.box(.05, 0, 0, .1, 1.35, 1.7, hex('#b5834b'));
    c.box(.12, .2, 0, .06, .12, 1.5, hex('#6b4527'));
    c.box(.12, 1.02, 0, .06, .12, 1.5, hex('#6b4527'));
    return c;
  },

  /* L'île : des feuilles découpées le long des courbes de niveau et empilées, comme une maquette de relief. */
  island() {
    const c = new Clay(), r = dice(23), STEP = .92;
    const bump = (x, z, a, b, w, h) => h * Math.exp(-((x - a) ** 2 + (z - b) ** 2) / (w * w));
    const raw = (x, z) => {
      const wob = 1.4 * Math.sin(x * .16 + z * .11) + 1.1 * Math.sin(z * .24 - x * .08 + 1) + .8 * Math.sin(x * .41 + 2) * Math.cos(z * .35) + .35 * Math.sin(x * .9) * Math.sin(z * .8 + 1);
      return bump(x, z, 4, -15, 21, 20) + bump(x, z, -25, -17, 17, 12) + bump(x, z, 31, -18, 15, 9.5) + bump(x, z, 20, 4, 10, 5) + bump(x, z, -16, 5, 9.5, 4.2) - bump(x, z, 2, 15, 9, 5) + wob * .5 - 2.6;
    };
    const top = (x, z) => Math.floor(raw(x, z) / STEP) * STEP;
    const sand = hex('#f0dcae'), greens = ['#7fa35a', '#8db063', '#74985a', '#9aba6c', '#86a862'].map(hex), rock = ['#c2b492', '#b3a584', '#cfc2a2'].map(hex), rim = hex('#fff6de');
    const N = 104, D = 66, X = i => -54 + 108 * i / N, Z = j => -42 + 68 * j / D, H = [];
    for (let i = 0; i <= N; i++) { H.push([]); for (let j = 0; j <= D; j++) H[i].push(raw(X(i), Z(j))); }
    for (let i = 0; i < N; i++) for (let j = 0; j < D; j++) {
      const at = [[i, j], [i, j + 1], [i + 1, j + 1], [i + 1, j]], h = at.map(([a, b]) => H[a][b]), low = Math.max(Math.floor(Math.min(...h) / STEP), -1), max = Math.floor(Math.max(...h) / STEP);
      for (let l = low; l <= max; l++) {
        const y = l * STEP, poly = [], cut = [];
        for (let k = 0; k < 4; k++) {
          const n = (k + 1) % 4, [a, b] = at[k], [d, e] = at[n], up = h[k] > y, next = h[n] > y;
          if (up) poly.push([X(a), y, Z(b)]);
          if (up !== next) { const f = (y - h[k]) / (h[n] - h[k]), q = [lerp(X(a), X(d), f), y, lerp(Z(b), Z(e), f)]; poly.push(q); cut.push(q); }
        }
        const col = l < 1 ? sand : l > 15 ? rock[l % 3] : greens[((l * 7) % 5 + 5) % 5];
        if (Math.min(...h) <= y + STEP) for (let k = 1; k + 1 < poly.length; k++) c.tri(poly[0], poly[k], poly[k + 1], col);
        for (let k = 0; k + 1 < cut.length; k += 2) {
          const [p, q] = [cut[k], cut[k + 1]], down = v => [v[0], y - STEP, v[2]], lip = v => [v[0], y - .16, v[2]];
          c.quad(p, q, lip(q), lip(p), rim);
          c.quad(lip(p), lip(q), down(q), down(p), V.mix(col, rock[1], .35));
        }
      }
    }
    /* village autour du port */
    const white = ['#ffffff', '#faf6ee', '#fdf8ea', '#f1f5fb'].map(hex), blue = hex('#3f7fdc'), tile = hex('#d9875a'), glow = hex('#ffcf7a'), done = [];
    for (let k = 0; k < 1400 && done.length < 78; k++) {
      const a = (r() - .5) * 2.7, d = 9 + r() * 22, x = 2 + Math.sin(a) * d * 1.2, z = 13 - Math.cos(a) * d * .85, y = top(x, z);
      if (y < .9 || y > 13.5 || done.some(q => Math.hypot(q[0] - x, q[1] - z) < 2.05)) continue;
      done.push([x, z]);
      const w = 1.15 + r() * .85, h = 1 + r() * 1.1, l = 1.15 + r() * .85, wall = white[Math.floor(r() * 4)], turn = (r() - .5) * .9;
      c.at(M.chain(M.move(x, y - .5, z), M.turn([0, 1, 0], turn)), () => {
        c.box(0, 0, 0, w, h + .5, l, wall);
        const kind = r();
        if (kind < .22) c.at(M.move(0, h + .5, 0), () => c.lathe([[w * .42, 0], [w * .4, .2], [w * .28, .44], [0, .58]], 10, [blue]));
        else if (kind < .48) c.box(0, h + .5, 0, w * 1.07, .12, l * 1.07, tile);
        else if (kind < .72) c.box(w * .18, h + .5, -l * .15, w * .5, .6, l * .5, wall);
        for (let i = 0; i < 2; i++) if (r() < .8) c.box((i - .5) * w * .5, .8 + r() * .15, l / 2, .22, .34, .04, r() < .6 ? glow : blue, r() < .75 ? .9 : 0);
        c.box((r() - .5) * w * .3, .46, l / 2, .28, .5, .05, blue);
      });
    }
    for (let k = 0, n = 0; k < 1200 && n < 120; k++) {
      const x = -46 + r() * 92, z = -36 + r() * 56, y = top(x, z);
      if (y < .9 || y > 14.6 || done.some(q => Math.hypot(q[0] - x, q[1] - z) < 1.4) || Math.hypot(x - 4, z + 15) < 6.5) continue;
      n++;
      const s = .6 + r() * .6;
      if (r() < .6) c.at(M.move(x, y - .1, z), () => c.lathe([[.08, 0], [.42 * s, .5 * s], [.36 * s, 1.6 * s], [0, 3.6 * s]], 6, ['#2f5f48', '#386c50', '#437a57'].map(hex)));
      else c.at(M.move(x, y - .1, z), () => c.lathe([[.1, 0], [.1, .5], [.85 * s, .8 * s], [.7 * s, 1.5 * s], [0, 1.9 * s]], 6, ['#7a6248', '#6f8f58', '#7d9d62', '#8dab6d'].map(hex)));
    }
    /* quais */
    c.box(2, -1.5, 9.6, 12, 2, 1.8, rock[2]);
    c.box(-4.2, -1.5, 13.4, 1.2, 1.9, 6.5, rock[2]);
    c.box(8.4, -1.5, 12.8, 1.2, 1.9, 5.4, rock[2]);
    return c;
  },
};

/* ---------- Documents imprimés sur les feuilles (4 × 2 cases) */
function printDocs() {
  const c = document.createElement('canvas'), g = c.getContext('2d'), r = dice(7);
  c.width = 2048; c.height = 1024;
  const bar = (x, y, w, h, col) => { g.fillStyle = col; g.fillRect(x, y, w, h); };
  const lines = (x, y, w, n, step, col = '#8d97a8', h = 5) => { for (let i = 0; i < n; i++) bar(x, y + i * step, w * (i % 5 === 4 ? .45 + r() * .3 : .86 + r() * .14), h, col); };
  const page = (i, paper, draw) => { /* une feuille de 512 × 717, tassée dans sa case carrée */
    g.save();
    g.beginPath();
    g.rect((i % 4) * 512, (i >> 2) * 512, 512, 512);
    g.clip();
    g.translate((i % 4) * 512, (i >> 2) * 512);
    bar(0, 0, 512, 512, paper);
    g.scale(1, 512 / 717);
    draw();
    g.restore();
  };
  page(0, '#fcfbf8', () => { bar(56, 60, 250, 24, '#2c3e63'); bar(56, 98, 150, 9, '#6f8fc7'); lines(56, 150, 400, 11, 21); lines(56, 410, 400, 11, 21); });
  page(1, '#ffffff', () => {
    const sky = g.createLinearGradient(0, 30, 0, 460);
    [[0, '#3a7bd5'], [.6, '#ffb88c'], [1, '#ffd9a8']].forEach(s => sky.addColorStop(...s));
    bar(30, 30, 452, 657, sky);
    g.fillStyle = '#fff2c9'; g.beginPath(); g.arc(330, 380, 46, 0, 7); g.fill();
    bar(30, 440, 452, 247, '#2b6ca3');
    for (let i = 0; i < 60; i++) bar(290 + (r() - .5) * 150, 450 + r() * 220, 30 + r() * 40, 4, '#ffd9a8aa');
    g.fillStyle = '#28456b'; g.beginPath(); g.moveTo(30, 440); g.lineTo(130, 330); g.lineTo(190, 390); g.lineTo(250, 350); g.lineTo(330, 440); g.fill();
  });
  page(2, '#fdfcf7', () => {
    bar(150, 46, 212, 18, '#3b3a44');
    for (let s = 0; s < 6; s++) {
      const y = 120 + s * 96;
      for (let l = 0; l < 5; l++) bar(44, y + l * 12, 424, 2, '#6a6a78');
      for (let n = 0; n < 9; n++) {
        const x = 84 + n * 42 + r() * 8, h = y + 48 - Math.floor(r() * 8) * 6;
        g.fillStyle = '#23232d'; g.beginPath(); g.ellipse(x, h, 9, 6.5, -.35, 0, 7); g.fill();
        bar(x + 6, h - 40, 3, 40, '#23232d');
        if (n % 3) bar(x - 36, h - 40, 45, 6, '#23232d');
      }
    }
  });
  page(3, '#ffffff', () => {
    bar(24, 40, 464, 40, '#2f9e63');
    for (let i = 0; i < 20; i++) { bar(24, 80 + i * 30, 464, 1.5, '#c3d4c9'); if (i % 2) bar(24, 81 + i * 30, 464, 28, '#eef7f1'); }
    for (let k = 0; k < 6; k++) { bar(24 + k * 93, 80, 1.5, 600, '#c3d4c9'); for (let i = 0; i < 19; i++) bar(34 + k * 93, 91 + i * 30, 26 + r() * 46, 8, k ? '#7f8f86' : '#33614a'); }
  });
  page(4, '#f9fafc', () => {
    const ink = ['#3a6fd0', '#b4497b', '#2f8f6b', '#6b7280', '#c4762e'];
    for (let i = 0, d = 0; i < 26; i++) { d = clamp(d + Math.floor(r() * 3) - 1, 0, 4); bar(22, 50 + i * 24, 16, 6, '#c3c9d4'); let x = 60 + d * 30; for (let k = 0; k < 1 + r() * 4 && x < 440; k++) { const w = 22 + r() * 76; bar(x, 50 + i * 24, w, 8, ink[Math.floor(r() * 5)]); x += w + 10; } }
  });
  page(5, '#ffffff', () => {
    bar(0, 0, 512, 108, '#3f7fdc'); bar(48, 40, 220, 22, '#ffffff'); bar(48, 74, 130, 8, '#cfe0fa');
    [70, 120, 95, 160, 210, 180].forEach((h, i) => bar(62 + i * 66, 390 - h, 42, h, i === 4 ? '#f6b52d' : '#7fb2f5'));
    bar(48, 392, 416, 3, '#44536e'); lines(48, 440, 416, 9, 24);
  });
  page(6, '#dcebf5', () => {
    g.lineWidth = 3;
    for (let i = 0; i < 9; i++) { g.strokeStyle = i ? '#9fc3dc' : '#8a7a52'; g.beginPath(); for (let a = 0; a <= 6.3; a += .1) { const d = 60 + i * 34 + 16 * Math.sin(a * 3 + 1) + 9 * Math.sin(a * 5 + i * .4); g.lineTo(350 + Math.cos(a) * d, 300 + Math.sin(a) * d); } g.stroke(); if (!i) { g.fillStyle = '#efe0b4'; g.fill(); } }
    g.strokeStyle = '#d2573f'; g.lineWidth = 6; g.setLineDash([18, 13]); g.beginPath(); g.moveTo(40, 660); g.bezierCurveTo(80, 420, 330, 620, 250, 330); g.stroke(); g.setLineDash([]);
    g.strokeStyle = '#4c6f92'; g.lineWidth = 3; g.beginPath(); g.arc(95, 110, 46, 0, 7); g.moveTo(95, 48); g.lineTo(95, 172); g.moveTo(33, 110); g.lineTo(157, 110); g.stroke();
  });
  page(7, '#fffdf4', () => {
    g.strokeStyle = '#a8472f'; g.lineWidth = 12; g.strokeRect(26, 26, 460, 665);
    bar(26, 150, 460, 8, '#a8472f');
    g.fillStyle = '#33241a'; g.textAlign = 'center';
    g.font = '600 62px Commissioner, "Cantarell", sans-serif'; g.fillText('To Troy', 256, 112);
    g.font = '700 132px Commissioner, "Cantarell", sans-serif'; g.fillText('gift.zip', 256, 330);
    g.font = '500 46px Commissioner, "Cantarell", sans-serif'; g.fillText('from the Greeks', 256, 420);
    g.lineWidth = 9; g.strokeStyle = '#a8472f'; g.save(); g.translate(256, 560); g.rotate(-.12); g.strokeRect(-150, -52, 300, 104); g.fillStyle = '#a8472f'; g.font = '700 60px Commissioner, "Cantarell", sans-serif'; g.fillText('FRAGILE', 0, 22); g.restore();
  });
  return c;
}

/* ---------- Noms écrits sur les coques : à gauche l'ancien, à droite le nouveau */
const NAMES = [...Array.from({ length: 12 }, (_, i) => ['IMG_' + (2041 + i * 7) + '.jpg', 'Corfu ' + String(i + 1).padStart(2, '0') + '.jpg']),
  ['nautilus', 'odysseus'], ['notes.txt', 'notes.txt'], ['song.flac', 'song.flac'], ['taxes.pdf', 'taxes.pdf']];

function printNames() {
  const c = document.createElement('canvas'), g = c.getContext('2d');
  c.width = 1024; c.height = 2048;
  g.fillStyle = '#ffffff'; g.fillRect(0, 0, 1024, 2048);
  g.textAlign = 'center'; g.textBaseline = 'middle'; g.fillStyle = '#16264a';
  NAMES.forEach((pair, row) => pair.forEach((name, col) => {
    let size = 86;
    do { g.font = '650 ' + size + 'px Commissioner, "Cantarell", sans-serif'; size -= 3; } while (g.measureText(name).width > 470);
    g.fillText(name, col * 512 + 256, row * 128 + 66);
  }));
  return c;
}
