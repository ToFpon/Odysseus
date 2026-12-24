/* Odysseus — petite boîte à outils WebGL 2, écrite pour ce site (aucune bibliothèque).
   Vecteurs = tableaux de 3 nombres ; matrices = 16 nombres rangés en colonnes, comme GLSL. */
'use strict';

const V = {
  add: (a, b) => [a[0] + b[0], a[1] + b[1], a[2] + b[2]],
  sub: (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]],
  mul: (a, k) => [a[0] * k, a[1] * k, a[2] * k],
  dot: (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2],
  cross: (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]],
  len: a => Math.hypot(a[0], a[1], a[2]),
  norm: a => { const l = Math.hypot(a[0], a[1], a[2]) || 1; return [a[0] / l, a[1] / l, a[2] / l]; },
  mix: (a, b, t) => a.map((x, i) => x + (b[i] - x) * t),
};

const clamp = (x, a = 0, b = 1) => Math.min(Math.max(x, a), b);
const lerp = (a, b, t) => a + (b - a) * t;
const smooth = (a, b, x) => { const t = clamp((x - a) / (b - a)); return t * t * (3 - 2 * t); };

/* hasard reproductible : la même flotte à chaque visite */
const dice = seed => () => {
  seed = (seed + 0x6D2B79F5) | 0;
  let t = Math.imul(seed ^ (seed >>> 15), 1 | seed);
  t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
  return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
};

/* « #4a7fd6 » → couleur linéaire */
const hex = s => [1, 3, 5].map(i => {
  const c = parseInt(s.slice(i, i + 2), 16) / 255;
  return c <= 0.04045 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4);
});

const M = {
  id: () => [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1],
  mul(a, b) {
    const o = new Array(16);
    for (let c = 0; c < 4; c++) for (let r = 0; r < 4; r++)
      o[c * 4 + r] = a[r] * b[c * 4] + a[4 + r] * b[c * 4 + 1] + a[8 + r] * b[c * 4 + 2] + a[12 + r] * b[c * 4 + 3];
    return o;
  },
  /* sx, sy : décentrement (comme un objectif à bascule) — déplace le sujet dans l'image sans changer la perspective */
  persp(fovy, aspect, near, far, sx = 0, sy = 0) {
    const t = 1 / Math.tan(fovy / 2);
    return [t / aspect, 0, 0, 0, 0, t, 0, 0, -sx, -sy, (far + near) / (near - far), -1, 0, 0, 2 * far * near / (near - far), 0];
  },
  look(eye, at, up) {
    const z = V.norm(V.sub(eye, at)), x = V.norm(V.cross(up, z)), y = V.cross(z, x);
    return [x[0], y[0], z[0], 0, x[1], y[1], z[1], 0, x[2], y[2], z[2], 0, -V.dot(x, eye), -V.dot(y, eye), -V.dot(z, eye), 1];
  },
  move: (x, y, z) => [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, x, y, z, 1],
  scale: (x, y = x, z = x) => [x, 0, 0, 0, 0, y, 0, 0, 0, 0, z, 0, 0, 0, 0, 1],
  /* rotation d'un angle autour d'un axe unitaire */
  turn(axis, a) {
    const [x, y, z] = axis, c = Math.cos(a), s = Math.sin(a), k = 1 - c;
    return [x * x * k + c, y * x * k + z * s, z * x * k - y * s, 0, x * y * k - z * s, y * y * k + c, z * y * k + x * s, 0,
      x * z * k + y * s, y * z * k - x * s, z * z * k + c, 0, 0, 0, 0, 1];
  },
  chain: (...ms) => ms.reduce(M.mul),
  apply(m, p) {
    return [m[0] * p[0] + m[4] * p[1] + m[8] * p[2] + m[12], m[1] * p[0] + m[5] * p[1] + m[9] * p[2] + m[13],
      m[2] * p[0] + m[6] * p[1] + m[10] * p[2] + m[14], m[3] * p[0] + m[7] * p[1] + m[11] * p[2] + m[15]];
  },
  dir: (m, d) => [m[0] * d[0] + m[4] * d[1] + m[8] * d[2], m[1] * d[0] + m[5] * d[1] + m[9] * d[2], m[2] * d[0] + m[6] * d[1] + m[10] * d[2]],
  inv(m) {
    const [a, b, c, d, e, f, g, h, i, j, k, l, n, o, p, q] = m;
    const A = a * f - b * e, B = a * g - c * e, C = a * h - d * e, D = b * g - c * f, E = b * h - d * f, F = c * h - d * g;
    const G = i * o - j * n, H = i * p - k * n, I = i * q - l * n, J = j * p - k * o, K = j * q - l * o, L = k * q - l * p;
    const t = 1 / (A * L - B * K + C * J + D * I - E * H + F * G);
    return [(f * L - g * K + h * J) * t, (c * K - b * L - d * J) * t, (o * F - p * E + q * D) * t, (k * E - j * F - l * D) * t,
      (g * I - e * L - h * H) * t, (a * L - c * I + d * H) * t, (p * C - n * F - q * B) * t, (i * F - k * C + l * B) * t,
      (e * K - f * I + h * G) * t, (b * I - a * K - d * G) * t, (n * E - o * C + q * A) * t, (j * C - i * E - l * A) * t,
      (f * H - e * J - g * G) * t, (a * J - b * H + c * G) * t, (o * B - n * D - p * A) * t, (i * D - j * B + k * A) * t];
  },
};

/* Un contexte WebGL 2 et ce qu'il faut autour : programmes, maillages, textures, images de travail. */
class Stage {
  constructor(canvas) {
    const gl = this.gl = canvas.getContext('webgl2', { antialias: false, alpha: false, depth: false, stencil: false, powerPreference: 'high-performance' });
    if (!gl) throw new Error('WebGL 2 absent');
    this.canvas = canvas;
    this.aniso = gl.getExtension('EXT_texture_filter_anisotropic');
    this.parallel = gl.getExtension('KHR_parallel_shader_compile');
    this.programs = [];
    this.empty = gl.createVertexArray();
  }

  /* Tous les programmes sont lancés d'abord, vérifiés ensuite (`ready`) : la page ne se fige pas pendant leur préparation. */
  program(name, vs, fs) {
    const gl = this.gl, id = gl.createProgram(), parts = [];
    for (const [type, src] of [[gl.VERTEX_SHADER, vs], [gl.FRAGMENT_SHADER, fs]]) {
      const s = gl.createShader(type);
      gl.shaderSource(s, '#version 300 es\nprecision highp float;\nprecision highp int;\n' + src.trim());
      gl.compileShader(s);
      gl.attachShader(id, s);
      parts.push(s);
    }
    gl.linkProgram(id);
    const p = { name, id, parts, at: {} };
    this.programs.push(p);
    return p;
  }

  async ready() {
    const gl = this.gl;
    for (const p of this.programs) {
      while (this.parallel && !gl.getProgramParameter(p.id, this.parallel.COMPLETION_STATUS_KHR)) await new Promise(r => setTimeout(r, 8));
      if (!gl.getProgramParameter(p.id, gl.LINK_STATUS))
        throw new Error(p.name + ' : ' + (p.parts.map(s => gl.getShaderInfoLog(s)).join('\n').trim() || gl.getProgramInfoLog(p.id)));
      const n = gl.getProgramParameter(p.id, gl.ACTIVE_UNIFORMS);
      for (let i = 0; i < n; i++) {
        const u = gl.getActiveUniform(p.id, i).name, k = u.replace('[0]', '');
        p.at[k] = gl.getUniformLocation(p.id, u);
      }
      const b = gl.getUniformBlockIndex(p.id, 'Frame');
      if (b !== gl.INVALID_INDEX) gl.uniformBlockBinding(p.id, b, 0);
      gl.useProgram(p.id);
      let unit = 0;
      for (const k of Object.keys(p.at)) if (/^t[A-Z]/.test(k)) { gl.uniform1i(p.at[k], unit); p.at[k] = unit++; }
    }
  }

  use(p, textures = {}, values = {}) {
    const gl = this.gl;
    gl.useProgram(p.id);
    for (const k in textures) if (k in p.at) { gl.activeTexture(gl.TEXTURE0 + p.at[k]); gl.bindTexture(gl.TEXTURE_2D, textures[k]); }
    for (const k in values) {
      const v = values[k], l = p.at[k];
      if (l === undefined) continue;
      if (typeof v === 'number') gl.uniform1f(l, v);
      else if (v.length === 16) gl.uniformMatrix4fv(l, false, v);
      else if (v.length > 16) gl.uniform4fv(l, v);
      else gl['uniform' + v.length + 'fv'](l, v);
    }
  }

  buffer(data, usage) {
    const gl = this.gl, b = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, b);
    gl.bufferData(gl.ARRAY_BUFFER, data, usage || gl.STATIC_DRAW);
    return b;
  }

  /* layouts : [[tampon, [[place, taille], …], par exemplaire ?], …] ; index facultatif */
  mesh(count, layouts, index, mode) {
    const gl = this.gl, vao = gl.createVertexArray();
    gl.bindVertexArray(vao);
    for (const [buf, attrs, per] of layouts) {
      gl.bindBuffer(gl.ARRAY_BUFFER, buf);
      const stride = attrs.reduce((n, a) => n + a[1], 0) * 4;
      let off = 0;
      for (const [loc, size] of attrs) {
        gl.enableVertexAttribArray(loc);
        gl.vertexAttribPointer(loc, size, gl.FLOAT, false, stride, off);
        if (per) gl.vertexAttribDivisor(loc, 1);
        off += size * 4;
      }
    }
    if (index) {
      gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, gl.createBuffer());
      gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, index, gl.STATIC_DRAW);
    }
    gl.bindVertexArray(null);
    return { vao, count, index: index && (index instanceof Uint32Array ? gl.UNSIGNED_INT : gl.UNSIGNED_SHORT), mode: mode ?? gl.TRIANGLES };
  }

  draw(m, copies = 0, count = m.count) {
    const gl = this.gl;
    gl.bindVertexArray(m.vao);
    if (m.index) copies ? gl.drawElementsInstanced(m.mode, count, m.index, 0, copies) : gl.drawElements(m.mode, count, m.index, 0);
    else copies ? gl.drawArraysInstanced(m.mode, 0, count, copies) : gl.drawArrays(m.mode, 0, count);
  }

  /* un triangle qui couvre tout l'écran */
  full() {
    this.gl.bindVertexArray(this.empty);
    this.gl.drawArrays(this.gl.TRIANGLES, 0, 3);
  }

  texture(w, h, { format, data, mips, repeat, near } = {}) {
    const gl = this.gl, t = gl.createTexture(), f = format || gl.RGBA8;
    gl.bindTexture(gl.TEXTURE_2D, t);
    if (data) gl.texImage2D(gl.TEXTURE_2D, 0, f, gl.RGBA, gl.UNSIGNED_BYTE, data);
    else gl.texStorage2D(gl.TEXTURE_2D, mips ? 1 + Math.floor(Math.log2(Math.max(w, h))) : 1, f, w, h);
    const wrap = repeat ? gl.REPEAT : gl.CLAMP_TO_EDGE;
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, wrap);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, wrap);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, near ? gl.NEAREST : mips ? gl.LINEAR_MIPMAP_LINEAR : gl.LINEAR);
    gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, near ? gl.NEAREST : gl.LINEAR);
    if (mips && data) gl.generateMipmap(gl.TEXTURE_2D);
    if (mips && this.aniso) gl.texParameterf(gl.TEXTURE_2D, this.aniso.TEXTURE_MAX_ANISOTROPY_EXT, 8);
    return t;
  }

  /* image de travail : couleur (lissée par MSAA ou texture directe), profondeur facultative */
  target(w, h, { format, samples = 0, depth = false, mips = false } = {}) {
    const gl = this.gl, f = format || gl.RGB10_A2, t = { w, h, fbo: gl.createFramebuffer(), keep: [] };
    gl.bindFramebuffer(gl.FRAMEBUFFER, t.fbo);
    if (samples) {
      const c = gl.createRenderbuffer();
      gl.bindRenderbuffer(gl.RENDERBUFFER, c);
      gl.renderbufferStorageMultisample(gl.RENDERBUFFER, samples, f, w, h);
      gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.RENDERBUFFER, c);
      t.keep.push(c);
    } else {
      t.tex = this.texture(w, h, { format: f, mips });
      gl.framebufferTexture2D(gl.FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, t.tex, 0);
    }
    if (depth) {
      const d = gl.createRenderbuffer();
      gl.bindRenderbuffer(gl.RENDERBUFFER, d);
      gl.renderbufferStorageMultisample(gl.RENDERBUFFER, samples, gl.DEPTH_COMPONENT24, w, h);
      gl.framebufferRenderbuffer(gl.FRAMEBUFFER, gl.DEPTH_ATTACHMENT, gl.RENDERBUFFER, d);
      t.keep.push(d);
    }
    return t;
  }

  free(t) {
    if (!t) return;
    const gl = this.gl;
    gl.deleteFramebuffer(t.fbo);
    if (t.tex) gl.deleteTexture(t.tex);
    t.keep.forEach(r => gl.deleteRenderbuffer(r));
  }

  into(t) {
    const gl = this.gl;
    gl.bindFramebuffer(gl.FRAMEBUFFER, t ? t.fbo : null);
    gl.viewport(0, 0, t ? t.w : this.canvas.width, t ? t.h : this.canvas.height);
  }
}
