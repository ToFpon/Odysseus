/* Odysseus — tout ce qui se calcule sur la carte graphique : la mer, le ciel, le papier, la lumière.
   Rien n'est chargé : ni image, ni modèle, ni bibliothèque. */
'use strict';

/* Ce que toutes les scènes partagent, envoyé une fois par image (en vec4 seulement : l'alignement est alors évident). */
const FRAME = [
  ['VP', 16], ['IVP', 16],
  ['cam', 4],      // position de la caméra ; temps
  ['sun', 4],      // direction de l'astre ; rayon de son disque
  ['sunC', 4],     // sa lumière ; force de son halo
  ['zen', 4],      // ciel au zénith ; étoiles
  ['mid', 4],      // ciel moyen ; nuages
  ['hor', 4],      // ciel à l'horizon ; finesse de la bande
  ['amb', 4],      // lumière ambiante ; lanternes allumées
  ['deep', 4],     // eau profonde ; écume
  ['scat', 4],     // lumière dans les crêtes ; clapot
  ['ship', 4],     // bateau : x, z, cap ; sillage
  ['beam', 4],     // phare : x, z, angle ; force
  ['misc', 4],     // brume ; finesse d'un pixel ; éclair ; 1 = image miroir
  ['view', 4],     // largeur, hauteur de l'image ; lune (0 soleil, 1 lune, 2 œil) ; pluie
  ['W', 32],       // vagues : direction (x, z), nombre d'onde, hauteur
  ['Q', 32],       // vagues : phase, cambrure, longueur, –
  ['rip', 16],     // ronds dans l'eau : x, z, âge, force
];

/* smoothstep, mais aussi avec les bornes à l'envers (la norme ne le promet pas) */
const RAMP = `
float ramp(float a, float b, float x) { float t = clamp((x - a) / (b - a), 0., 1.); return t * t * (3. - 2. * t); }
vec3 ramp(vec3 a, vec3 b, vec3 x) { vec3 t = clamp((x - a) / (b - a), 0., 1.); return t * t * (3. - 2. * t); }
`;

const COMMON = RAMP + `
layout(std140) uniform Frame {
${FRAME.map(([n, s]) => n === 'VP' || n === 'IVP' ? `mat4 ${n};` : s > 4 ? `vec4 ${n}[${s / 4}];` : `vec4 ${n};`).join('\n')}
};
const float PI = 3.14159265;

/* couleurs gardées en racine carrée, jusqu'à 8 fois le blanc, sur 10 bits : ni bandes, ni extension */
vec3 enc(vec3 c) { return sqrt(clamp(c, 0., 8.) / 8.); }
vec3 dec(vec3 c) { return c * c * 8.; }

float hash(vec2 p) { vec3 q = fract(vec3(p.xyx) * .1031); q += dot(q, q.yzx + 33.33); return fract((q.x + q.y) * q.z); }

/* La houle : déplacement et normale (non normalisée) en un point. fine : taille d'une maille ou d'un pixel, au-dessous de
   laquelle une vague s'efface au lieu de scintiller. */
vec3 swell(vec2 p, float fine, out vec3 n) {
  vec3 d = vec3(0.);
  n = vec3(0., 1., 0.);
  for (int i = 0; i < 8; i++) {
    float a = W[i].w * clamp(Q[i].z / (fine * 2.5) - .6, 0., 1.);
    if (a <= 0.) continue;
    float th = W[i].z * dot(W[i].xy, p) + Q[i].x, s = sin(th), c = cos(th);
    d += vec3(W[i].x * Q[i].y * a * c, a * s, W[i].y * Q[i].y * a * c);
    n -= vec3(W[i].x * W[i].z * a * c, Q[i].y * W[i].z * a * s, W[i].y * W[i].z * a * c);
  }
  for (int i = 0; i < 4; i++) {
    if (rip[i].w <= 0.) continue;
    vec2 v = p - rip[i].xy;
    float r = length(v) + .001, x = r - rip[i].z * 3.2, e = rip[i].w * exp(-x * x * .7 - rip[i].z * .8) * ramp(0., 1.2, r);
    d.y += e * sin(x * 4.5);
    n.xz -= v / r * e * 4.5 * cos(x * 4.5);
  }
  return d;
}

/* Le ciel sans ses nuages : aussi la couleur de la brume et des reflets. */
vec3 sky(vec3 d) {
  float h = max(d.y, 0.), side = dot(normalize(d.xz + 1e-5), normalize(sun.xz + 1e-5));
  vec3 low = mix(mix(mid.rgb, hor.rgb, .35), hor.rgb, .5 + .5 * side);
  vec3 c = mix(low, mid.rgb, 1. - exp(-h * hor.w));
  c = mix(c, zen.rgb, ramp(.02, .85, h));
  float m = max(dot(d, sun.xyz), 0.);
  c += sunC.rgb * sunC.w * (pow(m, 6.) * .045 + pow(m, 40.) * .07 + pow(m, 260.) * .13);
  return c + vec3(.55, .65, 1.) * misc.z * .35;
}

vec3 haze(vec3 d) { return sky(normalize(vec3(d.x, abs(d.y) * .3 + .012, d.z))); }

vec3 fogged(vec3 c, vec3 p) {
  vec3 v = p - cam.xyz;
  float l = length(v), f = 1. - exp(-pow(l * misc.x, 1.35));
  return mix(c, haze(v / l), f);
}

/* le grand ciel d'en face éclaire ce qui tourne le dos au soleil */
float fill(vec3 n) { return .62 + .38 * n.y + .75 * max(dot(n, normalize(vec3(-sun.x, .32, -sun.z))), 0.); }

/* phare : combien de lumière reçoit un point */
float lit(vec3 p) {
  if (beam.w <= 0.) return 0.;
  vec2 v = p.xz - beam.xy;
  float l = length(v), a = abs(atan(sin(atan(v.x, v.y) - beam.z), cos(atan(v.x, v.y) - beam.z)));
  return beam.w * exp(-a * a * 260.) * ramp(2., 10., l) / (1. + l * .012);
}
`;

const FULL_VS = `
out vec2 uv;
void main() { uv = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2); gl_Position = vec4(uv * 2. - 1., 1., 1.); }`;

const S = {};

/* ---------- textures fabriquées au démarrage, toutes raccordables bord à bord */

/* clapot : une centaine de petites vagues ; rg = pente, b = hauteur, a = écume */
S.water = [FULL_VS, `
in vec2 uv; out vec4 o;
float h1(float n) { return fract(sin(n * 91.345) * 47453.5453); }
void main() {
  vec2 g = vec2(0.); float h = 0., f = 0.;
  for (int i = 0; i < 90; i++) {
    float k = float(i), r = 2. + 30. * pow(h1(k + .7), 1.6), a = (h1(k + 3.1) - .5) * 5.2;
    vec2 w = floor(vec2(cos(a), sin(a)) * r + .5);
    float l = max(length(w), 1.), e = pow(l, -1.25), t = 6.2831853 * (dot(w, uv) + h1(k + 9.));
    h += e * sin(t); g += e * w * cos(t); f += e * e * sin(t * 1. + 1.7);
  }
  o = vec4(g * .13 + .5, h * .3 + .5, ramp(.05, .5, h * .6 + f));
}`];

/* bruits de gradient : r masses, g volutes, b grain moyen, a grain fin */
S.noise = [FULL_VS, `
in vec2 uv; out vec4 o;
float h2(vec2 p) { vec3 q = fract(vec3(p.xyx) * .1031); q += dot(q, q.yzx + 33.33); return fract((q.x + q.y) * q.z); }
float side(vec2 i, vec2 f, vec2 c, float per) { float a = h2(mod(i + c, per) + per) * 6.2831853; return dot(vec2(cos(a), sin(a)), f - c); }
float gn(vec2 p, float per) {
  vec2 i = floor(p), f = p - i, u = f * f * f * (f * (f * 6. - 15.) + 10.);
  return mix(mix(side(i, f, vec2(0), per), side(i, f, vec2(1, 0), per), u.x), mix(side(i, f, vec2(0, 1), per), side(i, f, vec2(1), per), u.x), u.y);
}
float fbm(vec2 p, float per, int n) { float s = 0., a = .5; for (int i = 0; i < n; i++) { s += a * gn(p + float(i) * 5.3, per); p *= 2.; per *= 2.; a *= .5; } return s; }
void main() {
  float puff = 0., a = .5, per = 5.;
  for (int i = 0; i < 4; i++) { puff += a * abs(gn(uv * per + float(i) * 9.1, per)) * 2.; a *= .5; per *= 2.; }
  o = vec4(fbm(uv * 4., 4., 5) * 1.15 + .5, 1. - puff * 1.5, fbm(uv * 24. + 3., 24., 3) * 1.3 + .5, h2(gl_FragCoord.xy));
}`];

/* ---------- ciel */
S.sky = [`
out vec3 dir;
void main() {
  vec2 p = vec2((gl_VertexID << 1) & 2, gl_VertexID & 2) * 2. - 1.;
  gl_Position = vec4(p, 1., 1.);
  vec4 a = IVP * vec4(p, -1., 1.), b = IVP * vec4(p, 1., 1.);
  dir = b.xyz / b.w - a.xyz / a.w;
}`, `
in vec3 dir; out vec4 o;
uniform sampler2D tNoise;
void main() {
  vec3 d = normalize(dir), c = sky(d);
  float t = cam.w, m = dot(d, sun.xyz);
  /* l'astre */
  float rad = sun.w, ang = acos(clamp(m, -1., 1.)), px = misc.y * 1.5;
  if (rad > 0. && ang < rad * 1.2 && d.y > -.01) {
    float disc = ramp(rad + px, rad - px, ang), r = ang / rad;
    vec3 u = normalize(cross(vec3(0, 1, 0), sun.xyz)), w = cross(sun.xyz, u);
    vec2 q = vec2(dot(d, u), dot(d, w)) / sin(rad);
    vec3 body = mix(sunC.rgb, vec3(max(sunC.r, max(sunC.g, sunC.b))), .28) * (view.z > .5 ? 1.15 : .8) * (1. - .22 * r * r);
    if (view.z > .5) {
      float sea1 = texture(tNoise, q * .16 + .31).r, sea2 = texture(tNoise, q * .42 + .1).g;
      body *= .62 + .55 * ramp(.38, .62, sea1) + .18 * (sea2 - .5);
      body *= .55 + .45 * sqrt(max(1. - r * r, 0.));
    }
    c = mix(c, body, disc * ramp(-.004, .012, d.y));
  }
  /* voie lactée */
  if (zen.w > .01 && d.y > 0.) {
    vec3 axis = normalize(vec3(.62, .5, .42)); float across = dot(d, axis);
    vec3 e1 = normalize(cross(axis, vec3(0, 1, 0))), e2 = cross(axis, e1); vec2 q = vec2(atan(dot(d, e1), dot(d, e2)) * .318, across * .8);
    float dust = texture(tNoise, q * .9).r, fine = texture(tNoise, q * 2.7 + .3).g;
    float band = exp(-across * across * 13.), lane = ramp(.62, .4, texture(tNoise, q * vec2(1.6, 2.4) + .17).r) * exp(-across * across * 60.);
    band *= ramp(.2, .8, dust * .75 + fine * .3) * (1. - lane * .75) * ramp(-.02, .22, d.y);
    c += zen.w * band * mix(vec3(.07, .12, .30), vec3(.30, .24, .33), ramp(.42, .75, dust)) * .85;
  }
  /* nuages : des bancs, éclairés par la tranche du côté de l'astre */
  if (d.y > .002 && mid.w > 0.) {
    vec2 q = d.xz / (d.y + .13), w = vec2(t * .0011, t * .0006), s = normalize(sun.xz + 1e-4);
    vec2 bend = (texture(tNoise, q * .047 + w * .4).rb - .5) * .5;
    float big = texture(tNoise, (q + bend) * .085 + w).r, mass = texture(tNoise, (q + bend) * .24 + w * 1.6).r, puff = texture(tNoise, q * .62 + bend * .3 - w).g, fine = texture(tNoise, q * 1.7 + w * 2.).b;
    float n = big * .56 + mass * .27 + puff * .13 + fine * .06;
    float toward = texture(tNoise, (q + bend + s * .55) * .085 + w).r * .56 + texture(tNoise, (q + bend + s * .3) * .24 + w * 1.6).r * .27 + puff * .13 + fine * .06;
    float cov = mix(.74, .3, mid.w), a = ramp(cov, cov + .2, n), thick = ramp(cov + .04, cov + .42, n);
    float edge = clamp(.5 + (n - toward) * 4.2, 0., 1.) * (1. - thick * .55), close = pow(max(m, 0.), 6.);
    vec3 under = mix(mid.rgb, zen.rgb, .5) * .8 + hor.rgb * .08, glow = mix(hor.rgb, vec3(1.), .12) * .92 + sunC.rgb * (.05 + .22 * close);
    vec3 cl = mix(under, glow, edge) + sunC.rgb * close * (1. - thick) * .1;
    cl += vec3(.75, .82, 1.) * misc.z * (.4 + 1.2 * thick);
    cl = mix(sky(vec3(d.x, d.y * .5, d.z)), cl, ramp(.0, .2, d.y) * .85 + .15);
    c = mix(c, cl, a * ramp(.002, .07, d.y) * .94);
  }
  o = vec4(enc(c), 1.);
}`];

/* étoiles et fils des constellations : direction + (taille, éclat) */
S.stars = [`
layout(location = 0) in vec3 dir; layout(location = 1) in vec3 look; /* taille, éclat, teinte */
out vec3 col;
void main() {
  gl_Position = VP * vec4(cam.xyz + dir * 900., 1.);
  float tw = .75 + .25 * sin(cam.w * (1. + look.z * 3.) + look.z * 40.);
  col = mix(vec3(.72, .82, 1.), vec3(1., .86, .7), look.z) * look.y * tw * zen.w * ramp(.0, .16, dir.y);
  gl_PointSize = max(look.x * view.y / 900., 1.4);
}`, `
in vec3 col; out vec4 o;
void main() { vec2 q = gl_PointCoord * 2. - 1.; float r = dot(q, q); o = vec4(enc(col * exp(-r * 4.5)) * ramp(1., .6, r), 0.); }`];

/* ---------- mer */
S.sea = [`
layout(location = 0) in vec2 g;
uniform vec4 uFan; /* direction (x, z), demi-ouverture, finesse des rayons */
out vec3 P; out vec2 q;
void main() {
  float r = .45 * pow(7000., g.y), a = g.x * uFan.z, s = sin(a), c = cos(a);
  vec2 dir = vec2(uFan.x * c - uFan.y * s, uFan.x * s + uFan.y * c);
  q = cam.xz + dir * r;
  vec3 n, d = swell(q, r * uFan.w, n);
  P = vec3(q.x, 0., q.y) + d;
  gl_Position = VP * vec4(P, 1.);
}`, `
in vec3 P; in vec2 q; out vec4 o;
uniform sampler2D tWater, tNoise, tMirror, tShade;
uniform mat4 uShade; uniform vec4 uDark; /* ombres : force */
void main() {
  vec3 v = cam.xyz - P; float l = length(v); v /= l;
  float t = cam.w, fine = l * misc.y / max(abs(v.y), .06);
  vec3 n, d1 = swell(q, fine, n);
  float oil = calm(gl_FragCoord.xy / view.xy); /* de l'huile sur la mer : sous un texte, ni clapot ni paillettes */
  /* clapot à trois échelles, qui dérivent les unes sur les autres */
  vec2 k1 = texture(tWater, q * .017 + vec2(t * .0061, t * .0093)).xy - .5;
  vec2 k2 = texture(tWater, q.yx * .049 + vec2(-t * .013, t * .0107)).yx - .5;
  vec4 k3 = texture(tWater, q * .163 + vec2(t * .029, -t * .021));
  vec2 k4 = vec2(0.); float wake = 0.;
#ifndef POND
  k4 = (texture(tWater, q.yx * .57 + vec2(-t * .061, t * .047)).yx - .5) * ramp(60., 8., l);
#endif
  float wind = texture(tNoise, q * .0045 + t * .0008).r; /* le vent souffle par plaques */
  vec2 chop = (k1 * .42 + k2 * .46 + (k3.xy - .5) * .42 + k4 * .34) * scat.w * (.55 + .9 * wind) * (1. - .6 * oil);
#ifndef POND
  /* sillage du bateau : deux moustaches et une traîne qui bouillonne */
  vec2 rel = q - ship.xy; float cs = cos(ship.z), sn = sin(ship.z);
  vec2 w = vec2(rel.x * cs - rel.y * sn, -(rel.x * sn + rel.y * cs)); /* x : travers, y : derrière */
  float back = w.y;
  if (ship.w > 0. && back > -6. && back < 110.) {
    float arm = abs(abs(w.x) - .55 - max(back, 0.) * .2), fade = exp(-max(back, 0.) * .032) * ramp(-5., 0., back);
    float churn = texture(tNoise, vec2(w.x * .16, w.y * .07 - t * .12)).b * .6 + texture(tNoise, vec2(w.x * .37, w.y * .2 - t * .31)).b * .5;
    wake = (exp(-arm * arm * (5. / (1. + back * .12))) * .7 + exp(-w.x * w.x * (1.6 / (1. + back * .05))) * .95) * fade * mix(ramp(.36, .78, churn), .34 + .5 * churn, ramp(18., 70., l)) * ship.w;
    chop += vec2(sign(w.x), 0.) * exp(-arm * arm * 1.4) * fade * .22 * ship.w;
  }
#endif
  n.xz -= chop;
  vec3 N = normalize(n), sN = normalize(mix(N, vec3(0, 1, 0), ramp(60., 900., l) * .55));
  sN = normalize(sN + normalize(vec3(v.x, 0., v.z)) * .085 * scat.w * ramp(.55, .02, v.y)); /* de biais, on voit surtout la face tournée vers soi */
  float cosv = max(dot(sN, v), 0.), F = .02 + .98 * pow(1. - cosv, 5.);
  F = mix(F, min(F, .62), ramp(80., 700., l));
  vec3 R = reflect(-v, sN); R.y = sqrt(R.y * R.y + .0036); R = normalize(R);
  vec3 mirror = sky(R);
  /* objets reflétés (image miroir), brouillés par les vagues */
  vec2 side = normalize(vec2(-v.z, v.x)), tilt = vec2(dot(sN.xz, side), dot(sN.xz, normalize(v.xz)));
  vec2 bend = vec2(-tilt.x * .16, tilt.y * .34) * min(1., 14. / l + .25), here = gl_FragCoord.xy / view.xy;
  vec4 obj = vec4(0.);
#ifdef POND
  const int rays = 1;
#else
  const int rays = 4;
#endif
  for (int i = 0; i < rays; i++) { /* un reflet s'étire vers soi, comme une lanterne sur l'eau */
    vec4 s = texture(tMirror, here + bend * (1. + float(i) * .55) + vec2(0., (float(i) - .5 * float(rays - 1)) * .011 * scat.w));
    obj += vec4(s.rgb * s.rgb, s.a) / float(rays);
  }
  mirror = mirror * (1. - obj.a) + obj.rgb * 8.;
  /* dans l'eau : le fond, et la lumière prise dans les crêtes */
  float crest = clamp(P.y * (.5 / (.15 + W[0].w)) * .5 + .5, 0., 1.);
  float into = pow(max(dot(-v, normalize(sun.xyz + N * .45)), 0.), 3.);
  vec3 body = deep.rgb * (.65 + .5 * max(dot(N, vec3(0, 1, 0)), 0.) + .3 * crest);
  float shade = 0.;
  if (uDark.x > 0.) {
    vec4 s = uShade * vec4(P.x + chop.x * 1.5, 0., P.z + chop.y * 1.5, 1.);
    if (max(abs(s.x), abs(s.y)) < 1.) shade = texture(tShade, s.xy * .5 + .5).a * uDark.x;
  }
  body *= 1. - shade * .5;
  body += (1. - shade) * scat.rgb * (crest * crest * .16 + into * crest * .9 + max(dot(N, sun.xyz), 0.) * .07);
  vec3 c = mix(body, mirror, F);
  /* le chemin de lumière */
  float m = max(dot(R, sun.xyz), 0.), spark = ramp(.62, .95, k3.z) * ramp(260., 20., l);
  vec3 H = v + sun.xyz; float disc = sun.w * .6 / max(H.y, .03); H = normalize(H); /* un grand soleil fait un large chemin */
  vec2 slope = H.xz / max(H.y, .02) - N.xz / N.y; /* la pente qui manque pour renvoyer l'astre, et sa probabilité */
  float p = exp(-dot(slope, slope) / (2. * (mix(.016, .04, ramp(8., 420., l)) + disc * disc * .3))), far = ramp(30., 260., l);
  float facet = 0.;
#ifndef POND
  facet = texture(tWater, q * .41 + vec2(t * .05, -t * .037)).z * .6 + texture(tWater, q.yx * .93 + vec2(-t * .07, t * .06)).z * .4;
#endif
  float glint = mix(ramp(.98 - p * .5, 1.06 - p * .5, facet) * 4. + p * p * .3, p * (.75 + spark), far); /* de près, des éclats ; au loin, une nappe */
  c += (1. - shade) * (1. - obj.a) * (1. - .92 * oil) * sunC.rgb * (glint + pow(m, 34.) * .16 + pow(m, 9.) * .04) * ramp(-.12, .05, sun.y);
  /* phare, éclair */
  float b = lit(P);
  c += vec3(1., .86, .58) * b * (.1 + .5 * pow(max(dot(R, normalize(vec3(beam.x, 9., beam.y) - P)), 0.), 6.) + .25 * spark);
  c += vec3(.6, .7, 1.) * misc.z * (.05 + .3 * F);
#ifndef POND
  /* écume */
  vec2 fq = q + d1.xz * .4;
  float froth = texture(tNoise, fq * .043 + t * .004).b * .55 + texture(tNoise, fq.yx * .127 - t * .011).b * .45, lace = texture(tNoise, fq * .31 + t * .013).g;
  float foam = ramp(1.02 - deep.w * .34, 1.3 - deep.w * .3, crest * .72 + froth * .52 + (wind - .5) * .5) * (.35 + .65 * ramp(.45, .8, lace)) * deep.w + wake;
  vec3 white = amb.rgb * 1.15 + sunC.rgb * max(sun.y, 0.) * .6 + sunC.rgb * .12 + vec3(1., .86, .58) * b * .5 + misc.z * .5;
  c = mix(c, white, clamp(foam, 0., .92));
#endif
  o = vec4(enc(fogged(c, P)), 1.);
}`];

/* ---------- papier : le même pliage est bateau, feuille à plat, puis avion */
S.paper = [`
layout(location = 0) in vec3 a;      /* bateau */
layout(location = 1) in vec3 b;      /* avion */
layout(location = 2) in vec4 u;      /* place dans la feuille ; lueur de la lanterne ; flanc (-1, 1) ou 0 */
layout(location = 3) in vec3 e;      /* plis (coordonnées barycentriques) */
layout(location = 4) in vec4 i0;     /* x, z, cap, taille */
layout(location = 5) in vec4 i1;     /* hauteur ; pli (0 bateau, 1 feuille, 2 avion) ; lanterne ; document (-1 : blanc) */
layout(location = 6) in vec4 i2;     /* teinte ; éclat */
layout(location = 7) in vec4 i3;     /* tangage, roulis, poids sur l'eau, nom (-1 : aucun) */
out vec3 P, bar, mark; out vec4 look, tint; out vec2 leaf; flat out vec2 which;
void main() {
  float s1 = ramp(0., 1., i1.y), s2 = ramp(1., 2., i1.y), size = i0.w;
  vec3 q = vec3((u.x - .5) * 1.5, .22, (u.y - .5) * 2.12);
  q.y += sin(cam.w * 3.1 + i0.x * .7 + u.y * 3.4 + u.x * 1.6) * .13 * s1 * (1. - s2);
  vec3 p = mix(mix(a, q, s1), b, s2);
  p.y += (sin(s1 * PI) * .5 + sin(s2 * PI) * .42) * abs(u.x - .5) * 1.8; /* à mi-pli, les bords se relèvent */
  p *= size;
  float cp = cos(i3.x), sp = sin(i3.x), cr = cos(i3.y), sr = sin(i3.y);
  p = vec3(p.x * cr - p.y * sr, p.x * sr + p.y * cr, p.z);
  p = vec3(p.x, p.y * cp - p.z * sp, p.y * sp + p.z * cp);
  vec3 n, d = swell(i0.xy, size * .5, n) * i3.z;
  vec3 up = normalize(mix(vec3(0, 1, 0), n, i3.z)), f = vec3(sin(i0.z), 0., cos(i0.z)), r = normalize(cross(up, f));
  f = cross(r, up);
  P = vec3(i0.x, i1.x, i0.y) + d + r * p.x + up * p.y + f * p.z;
  look = vec4(i1.z * u.z * (1. - s1), u.z * u.z * (1. - s1), 0., 0.);
  tint = i2; bar = e; which = vec2(i1.w, i3.w);
  mark = vec3(.5 - u.w * a.z / 1.56, 1. - (a.y - .01) / .4, u.w * (1. - s1));
  float tile = max(floor(i1.w + .5), 0.);
  leaf = (vec2(mod(tile, 4.), floor(tile / 4.)) + clamp(u.xy, .015, .985)) / vec2(4., 2.);
  gl_Position = VP * vec4(P, 1.);
}`, `
in vec3 P, bar, mark; in vec4 look, tint; in vec2 leaf; flat in vec2 which; out vec4 o;
uniform sampler2D tDocs, tNames;
void main() {
  if (misc.w > .5 && P.y < -.12) discard;
  vec3 v = normalize(cam.xyz - P), N = normalize(cross(dFdx(P), dFdy(P)));
  if (dot(N, v) < 0.) N = -N;
  vec3 paper = texture(tDocs, leaf).rgb;
  vec2 at = (vec2(mark.z > 0. ? 0. : 1., max(which.y, 0.)) + clamp(mark.xy, .004, .996)) / vec2(2., 16.);
  vec3 ink = texture(tNames, at).rgb;
  if (which.x < 0.) paper = vec3(.93, .935, .93);
  if (which.y >= 0. && abs(mark.z) > .5 && mark.x > 0. && mark.x < 1. && mark.y > 0. && mark.y < 1.) paper *= ink;
  paper *= tint.rgb;
  float key = max(dot(N, sun.xyz), 0.), thru = max(dot(-N, sun.xyz), 0.);
  vec3 sunny = sunC.rgb * ramp(-.1, .06, sun.y);
  vec3 c = paper * (amb.rgb * fill(N) + sunny * key * .85) + paper * paper * vec3(1., .82, .62) * sunny * thru * .62;
  c *= 1. - look.y * .42;
  c += paper * vec3(1., .56, .2) * look.x * amb.w * 1.9; /* lanterne : le papier s'allume du dedans */
  c += paper * vec3(1., .86, .58) * lit(P) * 1.7;
  c += paper * vec3(.6, .7, 1.) * misc.z * .5 + paper * tint.a;
  vec3 w = fwidth(bar) * 1.1, g = ramp(vec3(0.), w + .01, bar); /* plis */
  float fold = 1. - min(min(g.x, g.y), g.z);
  c *= 1. - fold * .17 * ramp(.14, .0, max(w.x, max(w.y, w.z)));
  o = vec4(enc(fogged(c, P)), 1.);
}`];

/* lueurs : lanternes, étincelles — un point, une couleur */
S.glow = [`
layout(location = 0) in vec4 p; /* position ; taille */
layout(location = 1) in vec4 c; /* couleur ; 1 : posé sur la houle */
out vec3 col;
void main() {
  vec3 q = p.xyz;
  if (c.w > .5) { vec3 n; q += swell(p.xz, 1., n); }
  gl_Position = VP * vec4(q, 1.);
  float l = distance(q, cam.xyz);
  col = c.rgb * exp(-pow(l * misc.x, 1.35));
  float s = p.w * view.y / gl_Position.w;
  gl_PointSize = clamp(s, 1.5, 260.);
  col *= min(1., s / 1.5);
}`, `
in vec3 col; out vec4 o;
void main() { vec2 q = gl_PointCoord * 2. - 1.; float r = dot(q, q), g = exp(-r * 5.) * .55 + exp(-r * 42.) * 1.4; o = vec4(enc(col * g) * ramp(1., .7, r), 0.); }`];

/* la grande flotte : 100 500 lanternes, une par fichier */
S.fleet = [`
layout(location = 0) in vec4 s; /* x, z dans la nappe ; hasard ; rang d'arrivée 0..1 */
uniform vec4 uFleet; /* centre x, z ; avancée de l'ouverture ; force */
out vec3 col;
void main() {
  vec2 p = uFleet.xy + s.xy;
  vec3 n, d = swell(p, 5., n);
  vec3 q = vec3(p.x, .55, p.y) + d;
  gl_Position = VP * vec4(q, 1.);
  float l = distance(q, cam.xyz), in1 = ramp(0., .035, uFleet.z - s.w * .965);
  float near = view.y * .62 / gl_Position.w;
  float tw = .8 + .2 * sin(cam.w * (1.5 + s.z * 2.) + s.z * 60.);
  col = mix(vec3(1., .5, .17), vec3(1., .78, .45), s.z) * tw * uFleet.w * in1 * (1. + 2.5 * ramp(1., .2, uFleet.z - s.w * .965) * ramp(1.2, .9, uFleet.z));
  col *= clamp(near / 1.7, .08, 1.) * exp(-pow(l * misc.x * .35, 1.2));
  col *= 1. - .82 * ramp(420., 1450., l);
  col *= mix(vec3(1.), vec3(1., .66, .36), ramp(70., 420., l));
  gl_PointSize = clamp(near * 1.5, 1.7, 40.);
}`, `
in vec3 col; out vec4 o;
void main() { vec2 q = gl_PointCoord * 2. - 1.; float r = dot(q, q); o = vec4(enc(col * (exp(-r * 6.) * .8 + exp(-r * 40.) * 2.)) * ramp(1., .6, r), 0.); }`];

/* ---------- objets pleins : coque, dossiers, phare, cheval… (couleur ; a : lumière propre, ou -1 pour une toile) */
S.solid = [`
layout(location = 0) in vec3 p; layout(location = 1) in vec3 n; layout(location = 2) in vec4 c;
uniform mat4 uModel; uniform vec4 uWind; /* gonflement, frisson, – , – */
out vec3 P, N; out vec4 C;
void main() {
  vec3 q = p;
  if (c.a < -.5) { float k = -c.a - 1.; q.x += k * (uWind.x + uWind.y * sin(cam.w * 5. + p.y * 1.3 + p.z * .9)); }
  P = (uModel * vec4(q, 1.)).xyz; N = mat3(uModel) * n; C = c;
  gl_Position = VP * vec4(P, 1.);
}`, `
in vec3 P, N; in vec4 C; out vec4 o;
uniform vec4 uTone; /* teinte ajoutée ; fondu */
void main() {
  if (misc.w > .5 && P.y < -.1) discard;
  vec3 v = normalize(cam.xyz - P), n = C.a < -.5 ? normalize(cross(dFdx(P), dFdy(P))) : normalize(N);
  if (dot(n, v) < 0.) n = -n;
  vec3 sunny = sunC.rgb * ramp(-.1, .06, sun.y);
  float key = max(dot(n, sun.xyz), 0.), rim = pow(1. - max(dot(n, v), 0.), 3.);
  float warm = clamp((C.r - C.b) * 1.5, 0., 1.);
  vec3 dim = mix(amb.rgb, dot(amb.rgb, vec3(.35, .5, .15)) * vec3(1.22, 1., .72), warm * .85); /* l'or reste de l'or, même dans l'ombre bleue */
  vec3 c = C.rgb * (dim * fill(n) + sunny * key);
  c += sky(reflect(-v, n)) * rim * .22;
  if (C.a < -.5) c += C.rgb * C.rgb * vec3(1., .84, .66) * sunny * max(dot(-n, sun.xyz), 0.) * .8 + C.rgb * vec3(1., .58, .26) * amb.w * .55 * ramp(8.5, 1., P.y);
  else c += C.rgb * C.a * amb.w * 3.2;
  c += C.rgb * vec3(1., .86, .58) * lit(P) * 1.4 + C.rgb * vec3(.6, .7, 1.) * misc.z * .6;
  c += uTone.rgb;
  o = vec4(enc(fogged(c, P)), 1.);
}`];

/* faisceau du phare, rayons : volume transparent */
S.shaft = [`
layout(location = 0) in vec3 p; /* le long, en travers (-1..1), côté */
uniform vec4 uFrom, uTo; /* origine ; ouverture — direction ; longueur */
out vec2 k; out vec3 P;
void main() {
  vec3 d = uTo.xyz, s = normalize(cross(d, normalize(cam.xyz - (uFrom.xyz + d * p.x * uTo.w))));
  P = uFrom.xyz + d * p.x * uTo.w + s * p.y * (.4 + p.x * uTo.w * uFrom.w);
  k = p.xy; gl_Position = VP * vec4(P, 1.);
}`, `
in vec2 k; in vec3 P; out vec4 o; uniform vec4 uTone; uniform sampler2D tNoise;
void main() {
  if (P.y < 0.) discard;
  float e = 1. - k.y * k.y, dust = .7 + .6 * texture(tNoise, vec2(k.x * 2. - cam.w * .02, k.y * .2)).b;
  o = vec4(enc(uTone.rgb * uTone.w * e * e * exp(-k.x * 2.6) * ramp(0., .02, k.x) * ramp(1., .4, k.x) * ramp(4., 40., distance(P, cam.xyz)) * ramp(0., 7., P.y) * dust), 0.);
}`];

/* pluie : des traits */
S.rain = [`
layout(location = 0) in vec4 s; /* place 0..1 ; bout du trait */
uniform vec4 uRain; /* chute, vent x, vent z, force */
out float a;
void main() {
  vec3 box = vec3(46., 30., 46.), base = s.xyz * box;
  base.y -= uRain.x; base.xz += uRain.yz * uRain.x * .02;
  vec3 q = mod(base - cam.xyz, box) - box * .5 + cam.xyz;
  q += vec3(uRain.y * .02, -1., uRain.z * .02) * s.w * -1.1;
  gl_Position = VP * vec4(q, 1.);
  a = uRain.w * (1. - s.w * .8) * ramp(24., 6., distance(q, cam.xyz));
}`, `in float a; out vec4 o; void main() { o = vec4(enc((amb.rgb + .1 + misc.z) * .9) * a * .5, a * .22); }`];

/* éclairs et fils tendus : lignes lumineuses */
S.line = [`
layout(location = 0) in vec4 p; uniform vec4 uTone; out vec3 col;
void main() { gl_Position = VP * vec4(p.xyz, 1.); col = uTone.rgb * uTone.w * p.w; }`,
`in vec3 col; out vec4 o; void main() { o = vec4(enc(col), 0.); }`];

/* ---------- après la prise de vue : halo, étalonnage */
S.down = [FULL_VS, `
in vec2 uv; out vec4 o; uniform sampler2D tSrc; uniform vec4 uStep; /* un pixel de la source ; seuil */
void main() {
  vec2 s = uStep.xy;
  vec3 c = dec(texture(tSrc, uv).rgb) * 4.;
  for (int i = 0; i < 4; i++) { vec2 k = vec2(i & 1, i >> 1) * 2. - 1.; c += dec(texture(tSrc, uv + k * s).rgb); }
  c /= 8.;
  if (uStep.z > 0.) { float m = max(c.r, max(c.g, c.b)); c *= ramp(uStep.z, uStep.z * 2.6, m); }
  o = vec4(enc(c), 1.);
}`];

S.up = [FULL_VS, `
in vec2 uv; out vec4 o; uniform sampler2D tSrc, tAdd; uniform vec4 uStep; /* un pixel ; part du flou */
void main() {
  vec2 s = uStep.xy; vec3 c = vec3(0.);
  for (int i = 0; i < 4; i++) { vec2 k = vec2(i & 1, i >> 1) * 2. - 1.; c += dec(texture(tSrc, uv + k * s * .75).rgb) * 2.; }
  c += dec(texture(tSrc, uv + vec2(s.x * 1.5, 0.)).rgb) + dec(texture(tSrc, uv - vec2(s.x * 1.5, 0.)).rgb) + dec(texture(tSrc, uv + vec2(0., s.y * 1.5)).rgb) + dec(texture(tSrc, uv - vec2(0., s.y * 1.5)).rgb);
  o = vec4(enc(dec(texture(tAdd, uv).rgb) + c / 12. * uStep.z), 1.);
}`];

S.final = [FULL_VS, `
in vec2 uv; out vec4 o; uniform sampler2D tSrc, tGlow, tHaze, tNoise; uniform vec4 uLook, uVeil, uDim, uInside; /* exposition, halo, vignette, clarté permise sous un texte ; ombre derrière le texte (gauche, droite, bas, haut) ; sa couleur, partout */
/* courbe « neutre » de Khronos : garde les teintes, plie les hautes lumières */
vec3 tone(vec3 c) {
  float x = min(c.r, min(c.g, c.b)), off = x < .08 ? x - 6.25 * x * x : .04; c -= off;
  float p = max(c.r, max(c.g, c.b)); if (p < .76) return c;
  float q = 1. - .0576 / (p + .24 - .76); c *= q / p;
  return mix(c, vec3(q), 1. - 1. / (.15 * (p - q) + 1.));
}
void main() {
  vec3 c = dec(textureLod(tSrc, uv, 0.).rgb);
  float read = calm(uv), soft = max(uDim.w, read * .5);
  if (soft > .01) { /* là où on lit, la mer passe à l'arrière-plan : elle devient floue */
    vec2 full = vec2(textureSize(tSrc, 0)); float r = soft * full.y * .036, n = floor(mix(10., uInside.z, min(uDim.w * 4., 1.))), lod = max(log2(r * 3. / sqrt(n)), 0.);
    c = vec3(0.);
    for (float i = 0.; i < n; i++) { float k = i * 2.39996; c += dec(textureLod(tSrc, uv + sqrt((i + .5) / n) * vec2(cos(k), sin(k)) * r / full, lod).rgb) / n; }
  }
  c += mix(dec(texture(tGlow, uv).rgb), dec(texture(tHaze, uv).rgb) * 1.4, min(soft * 2., 1.)) * uLook.y; /* le halo aussi devient flou */
  vec2 q = uv - .5;
  c += vec3(1.7, 1.02, .42) * uInside.x * exp(-dot(q, q) * mix(16., .8, min(uInside.x, 1.))); /* on entre dans la lumière du dossier */
  c *= uLook.x * (1. - dot(q, q) * uLook.z);
  c = tone(c);
  float k = uVeil.x * ramp(.7, .02, uv.x) + uVeil.y * ramp(.36, .84, uv.x) + uVeil.z * ramp(.62, uInside.y, uv.y) + uVeil.w * ramp(.42, 1., uv.y);
  c = mix(c, uDim.rgb, clamp(max(k, uDim.w), 0., .92));
  /* sous un texte, rien ne dépasse une certaine clarté : le sombre reste tel quel, le clair s'y range, les teintes ne bougent pas */
  float L = max(dot(c, vec3(.2126, .7152, .0722)), 1e-4), low = uLook.w * .4, room = uLook.w - low;
  c *= mix(1., (min(L, low) + room * (1. - exp(-max(L - low, 0.) / room))) / L, read);
  c = mix(c * 12.92, 1.055 * pow(max(c, .0031308), vec3(1. / 2.4)) - .055, step(.0031308, c));
  c += (texelFetch(tNoise, ivec2(gl_FragCoord.xy) & 255, 0).a - .5) / 160.;
  o = vec4(c, 1.);
}`];

/* là où un texte passe : 1 dessous, 0 un peu plus loin (page.js, « de l'huile sur la mer »).
   Pour chacun, un rectangle, puis la largeur et la hauteur du fondu autour. */
const CALM = `
uniform vec4 uText[10];
float calm(vec2 p) {
  float k = 0.;
  for (int i = 0; i < 10; i += 2) k = max(k, 1. - length(max(max(uText[i].xy - p, p - uText[i].zw), 0.) / uText[i + 1].xy));
  return k * k * (3. - 2. * k);
}
`;
for (const k of ['sea', 'final']) S[k][1] = CALM + S[k][1];
S.pond = [S.sea[0], '#define POND\n' + S.sea[1]]; /* la même mer sous un texte, sans ce que le flou cacherait : bien plus vite dessinée */

const SHADERS = Object.fromEntries(Object.entries(S).map(([k, [v, f]]) =>
  [k, ['water', 'noise', 'down', 'up', 'final'].includes(k) ? [v, RAMP + 'vec3 enc(vec3 c) { return sqrt(clamp(c, 0., 8.) / 8.); }\nvec3 dec(vec3 c) { return c * c * 8.; }\n' + f] : [COMMON + v, COMMON + f]]));
