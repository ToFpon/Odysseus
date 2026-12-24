/* Images du site tirées de sa propre 3D, et captures de la page pour la relire.

   node tools/site-shots.js cards [DÉBUT FIN]        cartes postales : site/img/voyage/00.webp … 12.webp, et 07b (tempête calmée)
   node tools/site-shots.js social                   image des partages : site/img/social.jpg
   node tools/site-shots.js page LxH DOSSIER [NOM…]  la page à cette taille, un chapitre par image (top, features, dual…)

   Demande Playwright et Chromium (bac à sable de Claude). Le rendu y est logiciel : 2 à 3 secondes par image. */
'use strict';
const { chromium } = require('playwright'), http = require('http'), fs = require('fs'), path = require('path');

const site = path.join(__dirname, '..', 'site'), [what, ...args] = process.argv.slice(2), T = 47; /* l'instant choisi, toujours le même */
const kinds = { '.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.png': 'image/png', '.svg': 'image/svg+xml', '.woff2': 'font/woff2', '.webp': 'image/webp', '.jpg': 'image/jpeg' };

const server = http.createServer((q, r) => {
  let u = decodeURIComponent(q.url.split('?')[0]);
  if (u.endsWith('/')) u += 'index.html';
  fs.readFile(path.join(site, path.normalize(u)), (e, data) => { r.writeHead(e ? 404 : 200, { 'content-type': kinds[path.extname(u)] || 'text/plain' }); r.end(e ? '' : data); });
});

async function open(browser, width, height, scale = 1) {
  const page = await browser.newPage({ viewport: { width, height }, deviceScaleFactor: scale, hasTouch: width < 700 });
  page.on('pageerror', e => { console.error(e.stack); process.exitCode = 1; });
  await page.goto(`http://127.0.0.1:${server.address().port}/?3d&pose`);
  await page.waitForFunction('window.voyage && voyage.pose', null, { timeout: 120000 });
  await page.addStyleTag({ content: '*, *::before, *::after { transition: none !important } html { scroll-behavior: auto !important }' });
  return page;
}

async function cards(browser, from = 0, to = 12) {
  const page = await open(browser, 1600, 1000), out = path.join(site, 'img', 'voyage');
  fs.mkdirSync(out, { recursive: true });
  for (let k = +from; k <= +to; k++) for (const calm of k === 7 ? [0, 1] : [0]) {
    const data = await page.evaluate(([k, calm, T]) => {
      const v = voyage;
      for (const s of SCENES) s.veil = [0, 0, 0, 0]; /* l'ombre du texte vient de la feuille de style */
      Object.assign(v, { feast: false, scale: 1, s: k, goal: k, T, clock: T, lights: 1.2, theme: .5, calm, dim: 0, intro: 1 });
      v.resize();
      v.draw();
      return v.canvas.toDataURL('image/webp', .7);
    }, [k, calm, T]);
    const file = path.join(out, String(k).padStart(2, '0') + (calm ? 'b' : '') + '.webp');
    fs.writeFileSync(file, Buffer.from(data.split(',')[1], 'base64'));
    console.log(path.relative(site, file), Math.round(fs.statSync(file).size / 1024) + ' Ko');
  }
}

async function social(browser) {
  const page = await open(browser, 1200, 630);
  await page.addStyleTag({ content: `.bar nav, .bar .paper, .act, .fine, .hint, .route { display: none !important }
    .bar { padding: 2.6rem 4.4rem } .brand { font-size: 1.7rem } .brand img { width: 50px; height: 50px }
    #top .lead { max-width: 33rem; padding: 4.5rem 0 0; margin-left: -.4rem } #top h1 { font-size: 4.3rem } #top .lead p { font-size: 1.3rem; max-width: 27rem }` });
  await page.evaluate(T => {
    document.querySelector('#top .lead p').textContent = 'Fast, and at home on GNOME. Free software.';
    voyage.feast = false;
    voyage.resize();
    voyage.pose(T);
  }, T);
  const file = path.join(site, 'img', 'social.jpg');
  await page.screenshot({ path: file, type: 'jpeg', quality: 86 });
  console.log(path.relative(site, file), Math.round(fs.statSync(file).size / 1024) + ' Ko');
}

async function chapters(browser, size, dir, ...names) {
  const [w, h] = size.split('x').map(Number), page = await open(browser, w, h);
  fs.mkdirSync(dir, { recursive: true });
  for (const name of names.length ? names : await page.$$eval('.chapter', all => all.map(c => c.id))) {
    await page.evaluate(async ([name, T]) => {
      for (const i of document.images) i.loading = 'eager';
      scrollTo(0, document.getElementById(name).getBoundingClientRect().top + scrollY);
      await new Promise(r => setTimeout(r, 120));
      voyage.pose(T);
    }, [name, T]);
    await page.screenshot({ path: path.join(dir, name + '.png') });
    console.log(name);
  }
}

(async () => {
  const run = { cards, social, page: chapters }[what];
  if (!run) { console.error('cards, social ou page (voir en tête du fichier)'); process.exit(2); }
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const browser = await chromium.launch({ args: ['--use-gl=angle', '--use-angle=swiftshader', '--enable-unsafe-swiftshader', '--ignore-gpu-blocklist'] });
  await run(browser, ...args);
  await browser.close();
  server.close();
})();
